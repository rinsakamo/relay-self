"""Neutral non-ready registry rules remain known through ordinary L2/L1."""
import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest

from adapters.mineflayer.v02_production import observed_carried_stock, registry_table_catalog
from relay_v02.prerequisites import CarriedStock, ProductionCatalog, requirements_for
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_derived_goal_runtime import Backend, Body, requirement_goals

CATALOG = registry_table_catalog()
COOKIE = next(r for r in CATALOG.rules if r.product == "cookie")


def test_catalog_bounds_and_missing_quantity_fact():
    assert len(CATALOG.rules) > 500 and COOKIE.produced == 8
    assert dict(COOKIE.ingredients) == {"cocoa_beans": 1, "wheat": 2}
    stock = CarriedStock((("cocoa_beans", 1), ("wheat", 1)))
    assert requirements_for((), lambda p: p == "cookie", stock.count, {"TABLE_CRAFT"}) == ()
    options = requirements_for((), lambda p: p == "cookie", stock.count, {"TABLE_CRAFT"}, catalog=CATALOG)
    assert len(options) == 1 and options[0].item == "wheat" and options[0].minimum == 2
    unknown = CarriedStock((("cocoa_beans", None),))
    assert not requirements_for((), lambda p: p == "cookie", unknown.count, {"TABLE_CRAFT"}, catalog=CATALOG)


def test_complete_stock_rejects_unknown_and_duplicates():
    def item(name, count, slot):
        return SimpleNamespace(name=name,count=count,slot=slot)
    def view(*items, hand=True):
        return observed_carried_stock(SimpleNamespace(actor=object(), hand_ready=hand, inventory=items))
    assert view(item("wheat",1,9)).count("cocoa_beans") == 0
    assert view(item("wheat",1,9), item("stick",1,9)) is None
    assert view(item("unknown",1,9)) is None
    assert view(item("wheat",64,9),item("wheat",64,10)).count("wheat") == 128
    assert view(item("wheat",65,9)) is None
    assert view(hand=False) is None


class CatalogBody(Body):
    def __init__(self, *, unknown=False):
        super().__init__(("cookie","wheat",2,1,"TABLE_CRAFT",COOKIE.ingredients))
        self.rule=COOKIE
        # No ready recipe and no legacy rule for cookie.
        self.rules=()
        self.catalog = ProductionCatalog((COOKIE,))
        self.stock_unknown=unknown

    def publish(self, **kw):
        # Capture only the newly emitted frame. The actual queue may already
        # contain the before-probe when the after-probe is published.
        queue = self.frames
        captured = []
        self.frames = SimpleNamespace(put_nowait=captured.append)
        try:
            seq = super().publish(**kw)
        finally:
            self.frames = queue
        assert len(captured) == 1
        frame = captured[0]
        if self.stock_unknown:
            carried=None
        else:
            carried=CarriedStock(tuple(sorted((item,value) for item,value in self.counts.items() if value)))
        # Ingredient quantities are accessed through current full carried observation.
        frame=replace(frame, percepts=tuple(s for s in frame.percepts
                      if not (s.type=="Inventory" and s.subject in {"wheat","cocoa_beans"})),
                      production_catalog=self.catalog, carried_stock=carried)
        self.frames.put_nowait(frame)
        return seq


@pytest.mark.parametrize("mode",["normal","unknown","defer","stale"])
def test_runtime_nonlegacy_catalog_requirement(tmp_path, mode):
    async def scenario():
        root=tmp_path/"self"
        create(root,"必要な材料を確かめる。",[],world="minecraft")
        body=CatalogBody(unknown=mode=="unknown")
        backend=Backend(defer_first=mode=="defer",hold=mode=="stale")
        stop,worker,s=await started(root,backend,body)
        try:
            await until(lambda: backend.questions)
            options=backend.questions[0][1].get("next_goal_options",{})
            if mode=="unknown":
                assert not options
                return
            assert len(options)==1
            assert next(iter(options.values()))["product"]=="cookie"
            if mode=="stale":
                body.scope=("minecraft:overworld",2)
                body.publish()
                backend.release.set()
                await until(lambda: any(e["skill_id"]=="QUESTION" for e in events(s,"RUN_ENDED")))
                assert not requirement_goals(s) and not body.calls
            elif mode=="defer":
                await until(lambda: backend.deferred)
                assert requirement_goals(s) and not body.calls
            else:
                await until(lambda:any(e["skill_id"]=="PICKUP" for e in events(s,"RUN_ENDED")))
                await until(lambda:not requirement_goals(s))
                assert body.counts["wheat"]==2
                pickup = next(e for e in events(s, "RUN_ENDED") if e["skill_id"] == "PICKUP")
                assert pickup["reason"] == "OBSERVED_PICKUP"
        finally:
            stop.set()
            await asyncio.wait_for(worker,3)
    asyncio.run(scenario())


def test_catalog_lookup_only_visits_requested_product_rules():
    from relay_v02.prerequisites import ProductionCatalog, ProductionRule, requirements_for
    catalog = ProductionCatalog(tuple(ProductionRule(f"r:{i}", "TABLE_CRAFT", f"item_{i}",
                                                     (("stone", 2),)) for i in range(200)))
    checked = []
    def desired(name):
        checked.append(name)
        return name == "item_73"
    options = requirements_for((), desired, lambda _: 1, {"TABLE_CRAFT"},
                               catalog=catalog, products={"item_73"})
    assert checked == ["item_73"]
    assert len(options) == 1 and options[0].rule.product == "item_73"
