"""Information gaps and evidence lifetime are not elapsed-time cognition."""
from dataclasses import replace

import pytest

from relay_v02.area_exploration import AreaExploration
from relay_v02.decision import AREA_GOAL
from relay_v02.look import LookEntity, LookInterest, LookTerrain
from relay_v02.observations import EnvironmentCell, ObservedBlock, ObservedObjects
from relay_v02.perception import Frame, NearbySubject
from relay_v02.resume_motive import ResumeTarget
from relay_v02.walk import MoveIntentDirection, WalkView
from test_v02_area_move_history import frame as area_frame
from test_v02_area_move_history import offer
from test_v02_move_intent_cognition import frame, publish, setup


@pytest.mark.parametrize("reason", ["TERRAIN_UNKNOWN", "STANCE", "ENTITY_UNKNOWN"])
def test_local_unknown_stops_wait_for_related_gap_and_current_grant(reason):
    area = AreaExploration()
    first = offer(area, area_frame(1))
    area.finish_move(first, area_frame(2, walk=False), blocked=False, uncertain=True, reason=reason)
    for seq, time in ((3,60000),(4,600000),(5,3600000)):
        assert offer(area, replace(area_frame(seq), observed_at=time)) is None
    # Another direction independently qualified is not a failed same route.
    other = replace(area_frame(6), walk=WalkView("left",origin_xz=(0.,0.),direction_xz=(-1.,0.)))
    assert offer(area, other)
    pending = MoveIntentDirection("forward",(0.,1.),"UNKNOWN",reason,"a"*64)
    current = replace(area_frame(7,walk=False),move_intent_directions=(pending,))
    assert offer(area,current) is None
    assert offer(area,area_frame(8))
    assert not area.current_obstructions(area._frame)
    assert not area._blocked


def test_missing_pose_is_local_to_last_position_not_all_pending_routes():
    area = AreaExploration()
    earlier = offer(area,area_frame(1))
    area.finish_move(earlier,None,blocked=False,uncertain=True,reason="POSE_UNCONFIRMED")
    later = offer(area,area_frame(2,z=20))
    area.finish_move(later,None,blocked=False,uncertain=True,reason="POSE_UNCONFIRMED")
    missing = replace(area_frame(3,z=20,walk=False),percepts=())
    assert offer(area,missing) is None
    assert offer(area,area_frame(4,z=0)) is None
    assert offer(area,area_frame(5,z=20))


def test_unknown_local_search_waits_on_information_but_other_goal_can_compete():
    area = AreaExploration()
    scope = ("minecraft:overworld", 1)
    def seen(seq, cells=(), *, walk=True):
        return replace(area_frame(seq, walk=walk),observed_objects=ObservedObjects(*scope,tuple(cells),()))
    first = offer(area,seen(1))
    area.finish_move(first,seen(2,walk=False),blocked=False,uncertain=True,
                     reason="TERRAIN_UNKNOWN",goal_ids=("explore",))
    for seq in (3,4):
        current = replace(seen(seq),observed_at=seq*600000)
        attempt = offer(area,current)
        assert attempt and area.repeated_search(attempt,"explore",current)
        assert not area.repeated_search(attempt,"food",current)
    # Off-route positive evidence does not alter this particular stop.
    current=seen(5,(ObservedBlock(20,64,2,"stone"),))
    attempt=offer(area,current)
    assert area.repeated_search(attempt,"explore",current)
    # A newly observed relevant cell is a genuine material change.
    current=seen(6,(ObservedBlock(0,64,2,"stone"),))
    attempt=offer(area,current)
    assert attempt and not area.repeated_search(attempt,"explore",current)
    assert not area.current_obstructions(current)


def test_look_interest_vantage_and_complete_absence_not_elapsed_frames():
    scope=("minecraft:overworld",1)
    entity=LookEntity(7,1,"salmon",(0.,64.,8.))
    evidence=LookInterest(scope,2,entity,(0.,64.,0.))
    base=Frame("self","session",3,3,(),subject_origin=(0.,64.,0.),subject_scope=scope)
    assert evidence.present(replace(base,sequence=10000))
    incomplete=replace(base,nearby_subjects=(),nearby_subjects_complete=False,nearby_subjects_range=16)
    assert evidence.present(incomplete)
    assert not evidence.present(replace(incomplete,nearby_subjects_complete=True))
    moved=replace(base,subject_origin=(1.,64.,0.))
    assert not evidence.present(moved)
    currently=replace(moved,nearby_subjects=(NearbySubject(7,1,"salmon",(-1.,0.,8.),False),))
    assert evidence.present(currently)
    assert not evidence.present(replace(currently,nearby_subjects=(NearbySubject(7,2,"salmon",(-1.,0.,8.),False),)))
    terrain=LookInterest(scope,2,LookTerrain("chest",0,64,8,"chest"),(0.,64.,0.))
    assert terrain.present(replace(base,sequence=10000))
    assert not terrain.present(moved)
    assert not terrain.present(replace(base,environment_cells=(EnvironmentCell(*scope,0,64,8,"air"),)))


def test_paused_static_motive_retires_only_positive_target_change_or_body_scope():
    p,cap=setup()
    first=frame(1)
    publish(p,cap,first)
    scope=cap.motive_scope()
    target=ResumeTarget(*scope,AREA_GOAL,"MOVE",(1,63,0),"stone")
    assert cap.resume.pause(target,1)
    for seq in (2,258,9999):
        row=frame(seq)
        publish(p,cap,row)
        cap.reconsider_resume(row)
        assert cap.resume.pending==target
        assert cap.resume.match(target,seq,True)
    row=replace(frame(10000),observed_objects=ObservedObjects(*first.subject_scope,
        (ObservedBlock(1,63,0,"dirt"),),()))
    publish(p,cap,row)
    cap.reconsider_resume(row)
    assert cap.resume.pending is None
    assert not cap.resume.match(target,10001,True)
    assert not cap.resume.pause(target,10001)
