# RELEASE: first local DROP slice

DROP is opt-in only for the pinned, disposable Minecraft DEV connection. It
is not a default disposal policy. The ordinary SELECT gets one DROP candidate
only when all 36 storage slots are occupied and releasing one ordinary,
unmodified singleton dirt in a main inventory slot will free that slot. The
native owner rechecks the observed body, level epoch, empty nearby registry
and the exact server-synchronized player window before a single Minecraft
throw-one click on that slot. It never selects a different item, empties a
whole stack, changes the active hand, opens a container, or destroys an item
by administrative action.

The existing native effect journal reserves before sending. The effect
settles only when a fresh synchronized inventory shows that exact slot
cleared, and a new nearby, typed dirt item is separately observed in the
same body and level scope. A client-side predicted decrement, missing or
unrelated item, stale session, contradictory readback or canceled outstanding
effect cannot settle the row. Cancellation retires that request; it does not
purport to undo an already issued drop. There is no retry or new issuer.

DROP is not an assertion of who owns the spawned entity or who will pick it
up. DEPOSIT remains unavailable: a seen chest is not an opened, current,
bound container with authoritative feedback for both inventory sides.
Tests are CPU simulations; there is no hardware or Paper qualification.
