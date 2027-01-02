"""Bounded B1 boot probes for the existing profile store and shared backend."""

import asyncio
import json
import logging
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

from .budget import STRUCTURED_QUESTION_SECONDS, STRUCTURED_QUESTION_TOKENS, THINK_DEV_TOKENS
from .calibration import (
    calibration_inputs,
    dream_cue_calibration_input,
    move_intent_calibration_inputs,
    question_calibration_inputs,
    talk_calibration_input,
    viewer_claim_calibration_input,
    viewer_dream_calibration_input,
)
from .llama_backend import BUILD, CONTEXT, SWA_FIXED_BUILD, validate_engine
from .profile import Measurements, ProfileConfiguration, ProfilePreparation, ProfileStore, Sample
from .think import inspect_dialogue_dream, parse_dream, parse_question, parse_reply


async def _sample(handle):
    # Preserve the original future on bootstrap cancellation. Backend.close owns
    # terminal/idle proof for the active request; do not start another probe.
    raw = await asyncio.shield(handle.reply)
    if not handle.confirmed or handle.usage is None or not raw:
        raise ValueError("llama.cpp profile probe did not return a valid terminal result")
    return raw, handle.usage


async def measure_llama_profile(backend, configuration):
    if configuration.context_tokens != CONTEXT:
        raise ValueError("calibration context differs from the backend")
    samples = []
    observed_span = 0
    question_span = 0

    def record(kind, prompt, usage):
        nonlocal observed_span
        samples.append(Sample(kind, len(prompt), usage.input_tokens, usage.response_ms))
        observed_span = max(observed_span, usage.input_tokens + usage.output_tokens)

    selections, replies = calibration_inputs()
    for prompt, labels in selections:
        raw, usage = await _sample(backend.begin_select(prompt, labels))
        if raw not in labels:
            raise ValueError("invalid calibration label")
        record("SELECT", prompt, usage)

    for request in replies:
        raw, usage = await _sample(backend.begin_reply(request, max_tokens=THINK_DEV_TOKENS))
        if parse_reply(request, raw) is None:
            raise ValueError("invalid calibration THINK result")
        record("THINK", request.prompt, usage)

    async def question_sample(request):
        nonlocal question_span
        tokens, _ = request.depth.output_limits(structured=request.structured_output)
        raw, usage = await _sample(backend.begin_question(request, max_tokens=tokens))
        if (parse_question(request, raw) is None or
                "intent" not in json.loads(raw)["result"]):
            raise ValueError("invalid calibration QUESTION result")
        kind = "STRUCTURED_QUESTION" if request.structured_output else "QUESTION"
        samples.append(Sample(kind, len(request.prompt), usage.input_tokens, usage.response_ms))
        question_span = max(question_span, usage.input_tokens + usage.output_tokens)

    for request in question_calibration_inputs():
        await question_sample(request)

    # Keep the full v17 wire sequence in its original order. The new typed
    # contexts are measured only after that sequence has fully qualified.
    move_selection, route_question = move_intent_calibration_inputs()
    prompt, labels = move_selection
    raw, usage = await _sample(backend.begin_select(prompt, labels))
    if raw not in labels:
        raise ValueError("invalid calibration label")
    record("SELECT", prompt, usage)
    await question_sample(route_question)
    selections = (*selections, move_selection)

    # Append the typed TALK protocol, not a new runtime recognition call.
    talk = talk_calibration_input()
    raw, usage = await _sample(backend.begin_reply(talk, max_tokens=THINK_DEV_TOKENS))
    parsed = parse_reply(talk, raw)
    if parsed is None or parsed.shared_utterance is None:
        raise ValueError("invalid calibration TALK result")
    record("THINK", talk.prompt, usage)

    # The eighteenth probe exercises a real fitted DREAM with source-bound
    # recall cues, not a new ordinary recognition or recall-time LLM call.
    dream = dream_cue_calibration_input()
    raw, usage = await _sample(backend.begin_dream(dream, admit=lambda: True, max_tokens=THINK_DEV_TOKENS))
    parsed = parse_dream(dream, raw)
    if parsed is None or not parsed.recall_cues:
        raise ValueError("invalid calibration DREAM cue result")
    record("THINK", dream.prompt, usage)

    # The original 18 probes remain in order. Qualify the new existing-L2
    # self-report and viewer-only DREAM wires without an extra runtime call.
    viewer = viewer_claim_calibration_input()
    raw, usage = await _sample(backend.begin_reply(viewer, max_tokens=THINK_DEV_TOKENS))
    parsed = parse_reply(viewer, raw)
    if (parsed is None or parsed.dialogue_claim_status != "PROPOSED"
            or parsed.dialogue_claim.value != "ミナ" or parsed.shared_utterance is None):
        raise ValueError("invalid calibration viewer claim result")
    record("THINK", viewer.prompt, usage)
    viewer_dream = viewer_dream_calibration_input()
    raw, usage = await _sample(backend.begin_dream(viewer_dream, admit=lambda: True, max_tokens=THINK_DEV_TOKENS))
    parsed, diagnostic = inspect_dialogue_dream(viewer_dream, raw)
    if parsed is None:
        raise ValueError(f"invalid calibration viewer DREAM cue result: {diagnostic}")
    # This profile measures structural compatibility and budget, not whether
    # the model chooses a useful optional tag. Keep this distinct from the
    # positive semantic DREAM experiment and never treat an empty tag as one.
    if not parsed.dialogue_cues:
        logging.getLogger(__name__).warning(
            "Viewer DREAM calibration structurally valid; cue production unverified: %s", diagnostic)
    else:
        logging.getLogger(__name__).info("Viewer DREAM calibration cue output: %s", diagnostic)
    record("THINK", viewer_dream.prompt, usage)

    # Store only the largest span observed to succeed, not 8192 as a claimed
    # measured limit. Do not silently turn this small probe into runtime budgets.
    # Only report labels actually boundary-checked by these probes. Each later
    # SELECT independently validates its own complete label set at dispatch.
    identifiers = tuple(dict.fromkeys(label for _, ids in selections for label in ids))
    return Measurements(observed_span, identifiers, tuple(samples), question_span)


async def probe_viewer_semantics(backend, observe):
    """Explicit synthetic study, not a boot/profile validity dependency.

    The caller owns connection/terminal proof and stores any synthetic raw
    output independently of Self, Memory, and performance measurements.
    A malformed or unqualified model response is an observed study failure,
    not a qualified answer or permission to use the result in production.
    """
    viewer = viewer_claim_calibration_input(recall=True)
    raw, _ = await _sample(backend.begin_reply(viewer, max_tokens=THINK_DEV_TOKENS))
    parsed = parse_reply(viewer, raw)
    utterance = parsed.shared_utterance if parsed else None
    claim_status = parsed.dialogue_claim_status if parsed else None
    valid = bool(parsed and claim_status != "REJECTED"
                 and (utterance is not None or parsed.talk_next == "WAIT"))
    bound = bool(valid and utterance and utterance.viewer_refs == ("viewer:1",))
    observe(dict(probe=21, raw_synthetic_output=raw, parsed=parsed is not None,
                 valid=valid, claim_status=claim_status,
                 talk_kind=utterance.talk_kind if utterance else None,
                 viewer_ref_count=len(utterance.viewer_refs) if utterance else 0,
                 expected_value_present=bool(utterance and "ミナ" in utterance.text),
                 quality="SOURCE_REFERENCED" if bound else "UNQUALIFIED" if valid else "INVALID"))

    recovery = viewer_dream_calibration_input(recover=True)
    raw, _ = await _sample(backend.begin_dream(recovery, admit=lambda: True, max_tokens=THINK_DEV_TOKENS))
    parsed, diagnostic = inspect_dialogue_dream(recovery, raw)
    bound = bool(parsed and parsed.dialogue_claim is not None
                 and parsed.dialogue_claim.value == "ボルダリング")
    observe(dict(probe=22, raw_synthetic_output=raw, parsed=parsed is not None,
                 valid=parsed is not None, expected_value_present=bound,
                 quality="SOURCE_REFERENCED" if bound else "UNQUALIFIED" if parsed else "INVALID",
                 **diagnostic))


def llama_profile_preparation(directory: Path, rig: dict, *, force=False, engine_build=BUILD, cache_prompt=False):
    """Use an operator-verified rig manifest; do not infer it from HTTP alias."""
    rig_fields = {
        "cpu",
        "gpu",
        "vram_bytes",
        "model_sha256",
        "quantization",
        "tokenizer_revision",
        "template_revision",
        "gpu_layers",
        "settings_sha256",
    }
    if not isinstance(rig, dict) or rig.keys() != rig_fields:
        raise ValueError("llama_cpp.profile.rig requires exact hardware/model/settings metadata")
    validate_engine(engine_build, cache_prompt)
    if cache_prompt and (
            rig["model_sha256"] != "c088a44859de42a1966851b552ba628c0ff4419b87c4622539d69430f40024ed"
            or rig["template_revision"] != "served-chat-template-sha256:"
               "031f45711a263bdb0b9642fdba78e2cdf6990d6d965a0873aae05da49682d0ec"
            or rig["tokenizer_revision"] != "gguf-embedded-sha256:" + rig["model_sha256"]):
        raise ValueError("cache reuse requires the verified Gemma model/tokenizer/template profile")
    inputs = dict(rig)
    configuration = ProfileConfiguration(
        backend="llama.cpp",
        backend_version=engine_build,
        context_tokens=CONTEXT,
        select_mode="GENERATED",
        **inputs,
    )

    # Include the protocol/probe revision in the key as well as the operator's
    # effective settings digest. Bump this tag if the measurements change.
    signature = (f"llama-profile-v28-viewer-spans-20-required:{THINK_DEV_TOKENS}:"
                 f"{STRUCTURED_QUESTION_TOKENS}:{STRUCTURED_QUESTION_SECONDS}:"
                 f"{configuration.settings_sha256}")
    if engine_build == SWA_FIXED_BUILD:
        signature += f":fixed-prefix-v2:cache={cache_prompt}"
    configuration = replace(configuration, settings_sha256=sha256(signature.encode()).hexdigest())

    async def identify(backend):
        if (getattr(backend, "engine_build", BUILD) != engine_build
                or getattr(backend, "cache_prompt", False) is not cache_prompt):
            raise ValueError("llama.cpp profile engine/cache differs from Backend")
        return configuration

    return ProfilePreparation(
        ProfileStore(directory), identify, measure_llama_profile, force,
        require_question=True, require_structured_question=True,
    )
