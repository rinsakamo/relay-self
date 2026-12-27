import asyncio

from relay_v02.menu import MENU_REASONS
from relay_v02.perception import Frame, State
from relay_v02.plugins import MockWorldBody, ObservedReceipt
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import started
from test_v02_menu_core import SelectMenu


class Furnace(MockWorldBody):
    native_session="furnace-repeat-cpu"

    def __init__(self):
        super().__init__()
        self.handlers={"WITHDRAW":True}
        self.output=1
        self.stock=0
        self.state=5
        self.calls=[]

    @property
    def target(self):
        return f"withdraw:1:2:7:{self.state}:2:300:1:iron_ingot"

    def publish(self, probe=None,proof=None):
        self.sequence += 1
        states=(State("BodyHealth",20),State("BodyHunger",20),State("Stationary",1),
                State("Threat",0),State("NearbyReady",1),State("HandReady",None),
                State("MenuStock",1,"extended"),State("MenuStock",1,"generic_menu"),
                State("MenuStock",1,"furnace_menu"),State("MenuStock",self.stock,"iron_ingot"))
        if self.output:
            states += (State("MenuOffer",1,self.target),)
        if proof:
            states += (State("MenuProof", 1, proof),)
        self.frames.put_nowait(Frame(*self.identity,self.sequence,self.sequence,states,native_probe=probe))
        return self.sequence

    async def operate(self, operation,target,ref):
        assert operation=="WITHDRAW" and target==self.target and self.output==1
        self.calls.append(target)
        before=self.publish(f"{ref.request_id}:before")
        ack=self.publish()
        self.output=0
        self.stock+=1
        self.state+=1
        after=self.publish(f"{ref.request_id}:after:0",f"{ref.request_id}:after|{target}")
        return ObservedReceipt(ref,after,MENU_REASONS[operation],operation,target,
                               self.native_session,before,ack,None,"SUCCESS")


def test_repeated_observed_oven_output(tmp_path):
    async def run():
        root=tmp_path/"self"
        create(root,"完成した加工品を回収したい。",[])
        body=Furnace()
        stop,worker,s=await started(root,SelectMenu(),body)
        try:
            await until(lambda:len(body.calls)==1)
            for _ in range(5):
                await s.perception.wait_through(body.publish())
                await asyncio.sleep(.01)
            assert len(body.calls)==1
            body.output=1
            body.state+=1 # positive actual server state, not a time-based reauthorization.
            for _ in range(6):
                await s.perception.wait_through(body.publish())
                await asyncio.sleep(.015)
            await until(lambda:len(body.calls)==2)
            assert body.stock==2 and body.calls[0]!=body.calls[1]
            for _ in range(5):
                await s.perception.wait_through(body.publish())
                await asyncio.sleep(.01)
            assert len(body.calls)==2
        finally:
            stop.set()
            await asyncio.wait_for(worker,3)
    asyncio.run(run())


class RunningFurnace(Furnace):
    """A finite recipe fixture: the Body, never SELECT, performs smelting."""
    def __init__(self):
        super().__init__()
        self.handlers = {"DEPOSIT": True, "WITHDRAW": True}
        self.output = 0
        self.carried_input, self.carried_fuel = 2, 1
        self.input_count, self.fuel = 0, 0

    def offers(self):
        rows = []
        if self.carried_input:
            rows.append(("DEPOSIT", f"deposit:1:2:7:{self.state}:3:301:2:raw_iron:input"))
        if self.carried_fuel:
            rows.append(("DEPOSIT", f"deposit:1:2:7:{self.state}:4:302:1:coal:fuel"))
        if self.output:
            rows.append(("WITHDRAW", self.target))
        return rows

    def publish(self, probe=None, proof=None):
        self.sequence += 1
        states = (State("BodyHealth",20), State("BodyHunger",20), State("Threat",0),
                  State("Stationary",1), State("NearbyReady",1), State("HandReady",None),
                  State("MenuStock",1,"extended"), State("MenuStock",1,"generic_menu"),
                  State("MenuStock",1,"furnace_menu"),
                  State("MenuStock",self.carried_input,"raw_iron"),
                  State("MenuStock",self.carried_fuel,"coal"),
                  State("MenuStock",self.stock,"iron_ingot"))
        states += tuple(State("MenuOffer",1,t) for _,t in self.offers())
        if proof:
            states += (State("MenuProof",1,proof),)
        self.frames.put_nowait(Frame(*self.identity,self.sequence,self.sequence,states,native_probe=probe))
        return self.sequence

    async def operate(self, operation, target, ref):
        assert (operation,target) in self.offers()
        self.calls.append((operation,target))
        before = self.publish(f"{ref.request_id}:before")
        ack = self.publish()
        if operation == "DEPOSIT" and target.endswith(":input"):
            self.input_count += self.carried_input
            self.carried_input = 0
        elif operation == "DEPOSIT" and target.endswith(":fuel"):
            self.fuel += self.carried_fuel
            self.carried_fuel = 0
        else:
            assert self.output == 1
            self.output = 0
            self.stock += 1
        self.state += 1
        after = self.publish(f"{ref.request_id}:after:0", f"{ref.request_id}:after|{target}")
        return ObservedReceipt(ref,after,MENU_REASONS[operation],operation,target,
                               self.native_session,before,ack,None,"SUCCESS")

    def complete_one(self):
        # Synthetic physical process advances after both actual prior normal
        # deposits; it cannot report output if fuel or input is absent.
        assert self.fuel and self.input_count and not self.output
        self.input_count -= 1
        self.output = 1
        if not self.input_count:
            self.fuel = 0
        self.state += 1
        return self.publish()


def test_normal_runtime_one_furnace_input_fuel_two_observed_outputs(tmp_path):
    async def run():
        root = tmp_path / "self"
        create(root, "物を加工して使いたい。", [], world="minecraft")
        body = RunningFurnace()
        stop, worker, session = await started(root, SelectMenu(), body)
        try:
            await until(lambda: body.carried_input == body.carried_fuel == 0)
            assert body.input_count == 2 and body.fuel == 1 and body.stock == 0
            for expected in (1,2):
                await session.perception.wait_through(body.complete_one())
                await until(lambda: body.stock == expected)
                for _ in range(3):
                    await session.perception.wait_through(body.publish())
                    await asyncio.sleep(.01)
            assert body.input_count == body.fuel == body.output == 0
            assert [op for op,_ in body.calls] == ["DEPOSIT","DEPOSIT","WITHDRAW","WITHDRAW"]
        finally:
            stop.set()
            await asyncio.wait_for(worker,3)
    asyncio.run(run())
