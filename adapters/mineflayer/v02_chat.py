"""Single-use public speech bindings, independent from physical acknowledgements."""

import asyncio
from time import time_ns

from relay_v02.chat import Speech, SpeechBinding
from relay_v02.plugins import ChatReceipt

from .process_session import MineflayerProcessError
from .python_protocol import MineflayerAdapterProtocolError, plain_line


class PublicChat:
    def __init__(self, mode):
        self.enabled = mode == "reply_public"
        self._offered = {}
        self._sending = asyncio.Lock()
        self._pending = None
        self._uncertain = False
        self._talk = None

    def offer(self, session_id, epoch, item):
        route = None
        if self.enabled and not self._uncertain:
            route = f"minecraft:public:{item.session_id}:{epoch}"
        speech = Speech(item.seq, item.text, item.sender, route)
        if route is not None:
            self._offered[item.seq] = SpeechBinding(session_id, speech)
            if len(self._offered) > 32:
                del self._offered[next(iter(self._offered))]
        return speech

    def invalidate(self):
        self._offered.clear()
        self._talk = None
        if self._pending is not None:
            future = self._pending[-1]
            if not future.done():
                self._uncertain = True
                future.set_result("UNKNOWN")

    def talk_available(self, channel, binding):
        scope = binding.channel
        return (self.enabled and not self._uncertain and channel is not None and channel.live
                and scope is not None and scope.kind == "WORLD" and scope.visibility == "PUBLIC"
                and binding.talk is not None and binding.speech.route == scope.route
                and self._offered.get(binding.speech.sequence) == SpeechBinding(binding.session_id, binding.speech))

    def begin_talk(self, channel, binding, parent):
        if self._talk is not None or not self.talk_available(channel, binding):
            return False
        self._talk = (binding, parent)
        return True

    def talk_current(self, channel, binding, parent):
        return (self._talk == (binding, parent) and channel is not None and channel.live
                and not self._uncertain)

    def decline_chat(self, channel, binding):
        if not self.talk_available(channel, binding):
            return False
        del self._offered[binding.speech.sequence]
        return True

    def end_talk(self, binding, parent):
        if self._talk != (binding, parent):
            return False
        self._talk = None
        self._offered.pop(binding.speech.sequence, None)
        return True

    async def send_talk_segment(self, channel, binding, text, ref, *, parent, ordinal):
        if (ordinal != 1 or not self.talk_current(channel, binding, parent)
                or (ref.self_id, ref.session_id, ref.run_id) !=
                   (parent.self_id, parent.session_id, parent.run_id)
                or ref.request_id == parent.request_id
                or not self.talk_available(channel, binding)):
            return ChatReceipt(ref, binding, "REJECTED")
        # Native reply protocol accepts exactly one input-bound line. Preserve
        # its one-shot reservation and return the original selected binding.
        receipt = await self.send(channel, SpeechBinding(binding.session_id, binding.speech), text, ref)
        return ChatReceipt(ref, binding, receipt.status)

    def acknowledge(self, item):
        if self._pending is None:
            return  # Late chat receipts never enter the physical RPC slot.
        request_id, source, future = self._pending
        if not future.done():
            matched = (item.request_id, item.input_seq) == (request_id, source)
            future.set_result(item.status if matched else "UNKNOWN")

    async def send(self, channel, binding, text, ref):
        source = binding.speech.sequence
        async with self._sending:
            if (
                not self.enabled
                or self._uncertain
                or not channel.live
                or binding.talk is not None
                or self._offered.get(source) != SpeechBinding(binding.session_id, binding.speech)
                or not plain_line(text)
                or text.lstrip().startswith("/")
            ):
                return ChatReceipt(ref, binding, "REJECTED")
            del self._offered[source]  # Consume once, before crossing the pipe.
            future = asyncio.get_running_loop().create_future()
            self._pending = ref.request_id, source, future
            status = "UNKNOWN"
            try:
                deadline = time_ns() // 1_000_000 + 750
                await channel.child.send_chat_reply(ref.request_id, source, text, deadline)
                status = await asyncio.shield(future)
            except MineflayerAdapterProtocolError:
                status = "REJECTED"
            except (OSError, MineflayerProcessError):
                pass  # May already have reached the child; never replay or settle as sent.
            finally:
                self._pending = None
                if status == "UNKNOWN":
                    self._uncertain = True
                    self._offered.clear()
            return ChatReceipt(ref, binding, status)
