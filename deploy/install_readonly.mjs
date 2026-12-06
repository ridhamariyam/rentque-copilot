// One-time, additive install of the copilot's read-only access on Rentque's
// database. Runs inside the Rentque app container (it uses the app's own
// `postgres` driver and DATABASE_URL); deploy/production_readonly.sh ships it.
//
// In ONE transaction it creates:
//   - schema `copilot` with the filtered views from db/copilot_views.sql
//   - login role `copilot_ro`: read-only by default, 5 s statement timeout,
//     SELECT on the copilot views only (no grant on any public table)
// It changes no existing table, role or privilege, and aborts with nothing
// changed if the schema or role already exists. Then it prints a report.
//
// Inputs (env): DATABASE_URL, COPILOT_VIEWS_B64 (base64 of the views SQL),
// COPILOT_RO_PASSWORD (64 hex chars).
import postgres from "postgres";

const views = Buffer.from(process.env.COPILOT_VIEWS_B64 ?? "", "base64").toString("utf8");
const password = process.env.COPILOT_RO_PASSWORD ?? "";
if (!/^[0-9a-f]{64}$/.test(password)) throw new Error("COPILOT_RO_PASSWORD must be 64 hex chars");
if (!views.includes("CREATE VIEW copilot.")) throw new Error("views SQL missing");
if (/\b(DROP|DELETE|TRUNCATE|UPDATE|INSERT|ALTER\s+TABLE)\b/i.test(views.replace(/--.*$/gm, ""))) {
  throw new Error("views SQL contains a destructive statement; refusing");
}

const sql = postgres(process.env.DATABASE_URL, { max: 1, onnotice: () => {} });
try {
  await sql.begin(async (tx) => {
    const [state] = await tx`
      select to_regnamespace('copilot') is not null as schema_exists,
             exists (select 1 from pg_roles where rolname = 'copilot_ro') as role_exists`;
    if (state.schema_exists || state.role_exists) {
      throw new Error(`already installed (schema=${state.schema_exists}, role=${state.role_exists}); nothing changed`);
    }
    await tx.unsafe("CREATE SCHEMA copilot");
    await tx.unsafe(views);
    await tx.unsafe(
      `CREATE ROLE copilot_ro LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION PASSWORD '${password}'`,
    );
    await tx.unsafe("ALTER ROLE copilot_ro SET default_transaction_read_only = on");
    await tx.unsafe("ALTER ROLE copilot_ro SET statement_timeout = '5s'");
    const [{ db }] = await tx`select quote_ident(current_database()) as db`;
    await tx.unsafe(`GRANT CONNECT ON DATABASE ${db} TO copilot_ro`);
    await tx.unsafe("GRANT USAGE ON SCHEMA copilot TO copilot_ro");
    await tx.unsafe("GRANT SELECT ON ALL TABLES IN SCHEMA copilot TO copilot_ro");
    await tx.unsafe("GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA copilot TO copilot_ro");
  });

  const [report] = await sql`
    select current_database() as database,
           coalesce(host(inet_server_addr()), 'local socket') as server,
           (select count(*)::int from pg_views where schemaname = 'copilot') as copilot_views,
           (select count(*)::int from information_schema.role_table_grants
             where grantee = 'copilot_ro' and table_schema <> 'copilot') as grants_outside_copilot,
           has_table_privilege('copilot_ro', 'public.customers', 'SELECT') as can_read_customers,
           has_table_privilege('copilot_ro', 'public.users', 'SELECT') as can_read_users,
           (select rolconfig from pg_roles where rolname = 'copilot_ro') as role_settings,
           (select string_agg(id::text, ',') from shops where is_demo) as demo_shop_id`;
  // Where the copilot should connect (no credentials printed).
  const target = new URL(process.env.DATABASE_URL);
  report.db_host = target.hostname;
  report.db_port = target.port || "5432";
  report.db_name = target.pathname.replace(/^\//, "");
  console.log("COPILOT_INSTALL_OK " + JSON.stringify(report));
} finally {
  await sql.end();
}
