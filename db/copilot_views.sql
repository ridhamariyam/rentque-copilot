-- The ONLY relations the copilot's read-only role can read.
--
-- Each view filters on per-transaction settings that copilot/db.py sets from
-- the server-side TenantContext:
--   app.shop_id   - the caller's tenant (required; unset => no rows at all)
--   app.outlet_id - the caller's branch for outlet-scoped roles (manager,
--                   staff); empty for owners/admins => whole shop
--
-- Views deliberately expose only the columns the tools need: no customer
-- phone/email, no buying_price (owner-only cost data in Rentque), no password
-- hashes. Views run with their owner's privileges (security_invoker is off),
-- so copilot_ro needs no grant on the base tables.
--
-- Expects an empty `copilot` schema to exist: copilot/demo/setup_db.py
-- recreates it locally; deploy/production_readonly.sh creates it once on
-- production (additive only, approved by the owner on 2026-12-06).

-- The caller's tenant, or NULL when unset (NULL never equals anything, so
-- every view below fails closed).
CREATE FUNCTION copilot.current_shop_id() RETURNS uuid
LANGUAGE sql STABLE AS $$
  SELECT nullif(current_setting('app.shop_id', true), '')::uuid
$$;

-- The caller's branch scope, or NULL for "the whole shop".
CREATE FUNCTION copilot.current_outlet_id() RETURNS uuid
LANGUAGE sql STABLE AS $$
  SELECT nullif(current_setting('app.outlet_id', true), '')::uuid
$$;

-- All branches of the caller's own shop. Not narrowed to the caller's branch
-- on purpose: a staff member naming another branch should get "you can't see
-- that branch", not "no such branch". Branch names are not sensitive.
CREATE VIEW copilot.outlets AS
SELECT o.id, o.name, o.code, o.is_active
FROM public.outlets o
WHERE o.shop_id = copilot.current_shop_id();

CREATE VIEW copilot.categories AS
SELECT c.id, c.name
FROM public.categories c
WHERE c.shop_id = copilot.current_shop_id();

CREATE VIEW copilot.products AS
SELECT p.id, p.category_id, p.name, p.description, p.is_active
FROM public.products p
WHERE p.shop_id = copilot.current_shop_id();

-- Physical items, narrowed to the caller's branch when they are outlet-scoped.
-- (Variations carry no shop_id; tenancy comes through the product.)
CREATE VIEW copilot.product_variations AS
SELECT v.id, v.product_id, v.outlet_id, v.color, v.size, v.rent_price,
       v.quantity, v.sku, v.is_available, v.status, v.created_at
FROM public.product_variations v
JOIN public.products p ON p.id = v.product_id
WHERE p.shop_id = copilot.current_shop_id()
  AND (copilot.current_outlet_id() IS NULL OR v.outlet_id = copilot.current_outlet_id());

-- Booking lines for the items the caller can see. Deliberately NOT narrowed by
-- booking_items.outlet_id: that is frozen at booking time, and an item that
-- has since been transferred still has to count its old bookings when
-- checking capacity. The item scope is a join on primary keys (not
-- `IN (SELECT ... FROM copilot.product_variations)`): with stale planner
-- statistics the subquery form degraded to a rescan per row (seconds instead
-- of milliseconds); key joins stay index lookups whatever the estimates.
CREATE VIEW copilot.booking_items AS
SELECT bi.id, bi.booking_id, bi.outlet_id, bi.product_id, bi.variation_id,
       bi.from_date, bi.to_date, bi.quantity, bi.status
FROM public.booking_items bi
JOIN public.product_variations v ON v.id = bi.variation_id
JOIN public.products p ON p.id = v.product_id
WHERE bi.shop_id = copilot.current_shop_id()
  AND p.shop_id = copilot.current_shop_id()
  AND (copilot.current_outlet_id() IS NULL OR v.outlet_id = copilot.current_outlet_id());

-- Order-level identifiers only (for naming conflicting bookings). No customer
-- columns.
CREATE VIEW copilot.bookings AS
SELECT b.id, b.booking_number, b.status
FROM public.bookings b
WHERE b.shop_id = copilot.current_shop_id();

CREATE VIEW copilot.maintenance_tasks AS
SELECT mt.id, mt.variation_id, mt.booking_id, mt.task_type, mt.status
FROM public.maintenance_tasks mt
JOIN public.product_variations v ON v.id = mt.variation_id
JOIN public.products p ON p.id = v.product_id
WHERE mt.shop_id = copilot.current_shop_id()
  AND p.shop_id = copilot.current_shop_id()
  AND (copilot.current_outlet_id() IS NULL OR v.outlet_id = copilot.current_outlet_id());
