import pytest

from copilot.errors import AmbiguousError, ForbiddenError, NotFoundError
from copilot.tools.inventory import search_inventory
from copilot.tools.schemas import SearchInventoryInput
from tests.factories import make_world


def q(query="", branch=None, limit=25):
    return SearchInventoryInput(query=query, branch=branch, limit=limit)


@pytest.fixture
def world(admin_conn):
    w = make_world(
        admin_conn,
        {"BR1": "MG Road, Kochi", "BR2": "Edappally, Kochi", "BR3": "Round North, Thrissur"},
    )
    w.item("Royal Maroon Lehenga", outlet="BR1", category="Bridal Lehenga", color="Maroon")
    w.item("Pastel Mint Lehenga", outlet="BR2", category="Bridal Lehenga", color="Mint")
    w.item("Kundan Choker Set", outlet="BR2", category="Bridal Jewellery Set", color="Gold")
    w.item("Ivory Sherwani", outlet="BR3", category="Groom Sherwani", color="Ivory")
    w.item("Old Gown", outlet="BR1", category="Reception Gown", product_active=False)
    return w


async def test_matches_name_category_plural_and_colour(ro_db, world):
    admin = world.admin()
    names = lambda out: sorted(i.product for i in out.items)  # noqa: E731
    assert names(await search_inventory(ro_db, admin, q("lehengas"))) == [
        "Pastel Mint Lehenga",
        "Royal Maroon Lehenga",
    ]
    assert names(await search_inventory(ro_db, admin, q("maroon lehenga"))) == [
        "Royal Maroon Lehenga"
    ]
    assert names(await search_inventory(ro_db, admin, q("bridal jewelry sets"))) == [
        "Kundan Choker Set"
    ]


async def test_empty_query_lists_all_active_items(ro_db, world):
    out = await search_inventory(ro_db, world.admin(), q())
    assert out.total_matched == 4 and out.branch == "all branches"
    assert "Old Gown" not in {i.product for i in out.items}


@pytest.mark.parametrize(
    "branch", ["Branch 2", "BR2", "br-02", "2", "Edappally", "edappally, kochi"]
)
async def test_branch_references_resolve(ro_db, world, branch):
    out = await search_inventory(ro_db, world.admin(), q(branch=branch))
    assert out.branch == "Edappally, Kochi"
    assert {i.product for i in out.items} == {"Pastel Mint Lehenga", "Kundan Choker Set"}


async def test_unknown_branch_lists_real_ones(ro_db, world):
    with pytest.raises(NotFoundError, match="Round North, Thrissur"):
        await search_inventory(ro_db, world.admin(), q(branch="Branch 9"))


async def test_ambiguous_branch_asks_which(ro_db, world):
    with pytest.raises(AmbiguousError) as err:
        await search_inventory(ro_db, world.admin(), q(branch="Kochi"))
    assert len(err.value.options) == 2


async def test_staff_see_only_their_branch(ro_db, world):
    out = await search_inventory(ro_db, world.staff("BR1"), q())
    assert out.branch == "MG Road, Kochi"
    assert [i.product for i in out.items] == ["Royal Maroon Lehenga"]


async def test_staff_asking_for_another_branch_is_refused(ro_db, world):
    with pytest.raises(ForbiddenError):
        await search_inventory(ro_db, world.manager("BR1"), q(branch="Branch 2"))


async def test_no_match_suggests_categories(ro_db, world):
    out = await search_inventory(ro_db, world.admin(), q("tuxedo"))
    assert out.total_matched == 0
    assert "Groom Sherwani" in out.category_suggestions


async def test_limit_and_truncation(ro_db, world):
    out = await search_inventory(ro_db, world.admin(), q(limit=2))
    assert len(out.items) == 2 and out.total_matched == 4 and out.truncated


async def test_other_tenants_items_are_invisible(ro_db, world, admin_conn):
    other = make_world(admin_conn, shop_name="Rival Rentals")
    other.item("Royal Maroon Lehenga", outlet="BR1")
    out = await search_inventory(ro_db, world.admin(), q("royal maroon"))
    assert out.total_matched == 1


async def test_query_text_is_data_not_sql(ro_db, world):
    out = await search_inventory(ro_db, world.admin(), q("'; DROP TABLE products; --"))
    assert out.total_matched == 0


async def test_sizes_match_exactly_and_single_letters_do_not_fuzzy_match(ro_db, admin_conn):
    w = make_world(admin_conn)
    w.item("Pearl Kaftan", outlet="BR1", category="Nikah Kaftan", size="L")
    w.item("Stone Kaftan", outlet="BR1", category="Nikah Kaftan", size="XL")
    w.item("Lace Lehenga", outlet="BR1", size="M")
    out = await search_inventory(ro_db, w.admin(), q("kaftan size L"))
    assert [i.product for i in out.items] == ["Pearl Kaftan"]
    out = await search_inventory(ro_db, w.admin(), q("L"))
    assert [i.product for i in out.items] == ["Pearl Kaftan"]
