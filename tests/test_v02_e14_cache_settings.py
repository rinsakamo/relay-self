"""One opt-in for SELECT and every THINK family, exact pinned server profile."""
import asyncio

import pytest

from relay_v02 import cli
from relay_v02.calibration import calibration_inputs, question_calibration_inputs
from relay_v02.llama_backend import BUILD, CONTEXT, SWA_FIXED_BUILD, LlamaBackend
from relay_v02.llama_profile import llama_profile_preparation
from test_v02_e9_conversation_repair import talk_request
from test_v02_llama_fixed_prefix import PINNED_RIG


class Capture(LlamaBackend):
    def _begin(self, body, *_args, **_kw):
        return body


@pytest.mark.parametrize(("build", "enabled"), [(BUILD,False), (SWA_FIXED_BUILD,False), (SWA_FIXED_BUILD,True)])
def test_one_cache_setting_shared_by_all_generation_routes(tmp_path, build, enabled):
    backend = Capture("http://127.0.0.1:1", "fixture", engine_build=build, cache_prompt=enabled)
    selections, replies = calibration_inputs()
    bodies = [backend.begin_select(prompt, labels) for prompt, labels in selections]
    bodies.extend(backend.begin_reply(request, max_tokens=256) for request in (*replies,talk_request()))
    bodies.extend(backend.begin_question(request) for request in question_calibration_inputs())
    # Imagine and Dream dispatch both use this exact common THINK method too.
    assert bodies and all(body["cache_prompt"] is enabled for body in bodies)
    config_file = tmp_path/"test.toml"
    config_file.write_text('directory="trial"\nbackend="llama_cpp"\nworld="mock_survival"\n'
                           '[llama_cpp]\nendpoint="http://127.0.0.1:1"\nmodel="fixture"\n'
                           f'expected_build="{build}"\ncache_prompt={str(enabled).lower()}\n'
                           '[llama_cpp.profile]\ndirectory="profile"\n[llama_cpp.profile.rig]\n'
                           + "".join(f'{k} = {v if isinstance(v, int) else chr(34)+v+chr(34)}\n'
                                     for k, v in PINNED_RIG.items()))
    configured=cli.config(config_file,False)[-3]
    assert configured.engine_build==build and configured.cache_prompt is enabled


@pytest.mark.parametrize(("build","flag"), [(BUILD,True), ("plain-v1.3.0",True),
                                            ("unsupported",False), (SWA_FIXED_BUILD,1),
                                            (SWA_FIXED_BUILD,"true")])
def test_cache_setting_fails_closed_for_old_unfixed_or_malformed_builds(build,flag):
    with pytest.raises(ValueError):
        LlamaBackend("http://127.0.0.1:1","fixture",engine_build=build,cache_prompt=flag)


@pytest.mark.parametrize(("served","slots","context","ok"),
                         [(SWA_FIXED_BUILD,1,CONTEXT,True),(BUILD,1,CONTEXT,False),
                          (SWA_FIXED_BUILD,2,CONTEXT,False),(SWA_FIXED_BUILD,1,4096,False)])
def test_connect_requires_exact_actual_single_slot_server(served,slots,context,ok):
    backend=LlamaBackend("http://127.0.0.1:1","fixture",engine_build=SWA_FIXED_BUILD,cache_prompt=True)
    def response(path, _body=None):
        return {"/props":dict(build_info=served,model_alias="fixture",total_slots=slots,
                              default_generation_settings=dict(n_ctx=context)),
                "/v1/models":{"data":[{"id":"fixture"}]},
                "/slots":[dict(n_ctx=context,is_processing=False)]}[path]
    backend._http=response
    if ok:
        asyncio.run(backend.connect())
    else:
        with pytest.raises(ValueError):
            asyncio.run(backend.connect())


def test_calibration_identity_build_and_cache_are_bound_and_separated(tmp_path):
    async def case():
        ids=set()
        for engine,cache in ((BUILD,False),(SWA_FIXED_BUILD,False),(SWA_FIXED_BUILD,True)):
            backend=LlamaBackend("http://127.0.0.1:1","fixture",engine_build=engine,cache_prompt=cache)
            prep=llama_profile_preparation(tmp_path,PINNED_RIG,engine_build=engine,cache_prompt=cache)
            measured=await prep.identify(backend)
            assert measured.backend_version==engine
            ids.add(measured.id)
            if engine==SWA_FIXED_BUILD:
                wrong=LlamaBackend("http://127.0.0.1:1","fixture",engine_build=engine,cache_prompt=not cache)
                with pytest.raises(ValueError):
                    await prep.identify(wrong)
        assert len(ids)==3
    asyncio.run(case())
