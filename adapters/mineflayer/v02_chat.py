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
        if self._pending is not None:
            future = self._pending[-1]
            if not future.done():
                self._uncertain = True
                future.set_result("UNKNOWN")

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
                or self._offered.get(source) != binding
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
