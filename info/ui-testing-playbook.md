# UI testing playbook — Flet + Playwright gotchas

A consolidated reference for **every recurring pitfall** encountered when driving the
wallet UI via Playwright in web mode. Read this BEFORE writing any UI test — it will save
20+ minutes per session.

Flet = Flutter web. Flutter renders to a canvas; the DOM is just an accessibility
overlay (`flt-semantics`). Most "normal" Playwright patterns (DOM `fill`, `click` on
text) are unreliable. The snippets below are battle-tested.

---

## 1. Start the app

```python
# background_process tool:
command:  venv/bin/flet run --web --port 8550 src/main.py
ready:    {"port": 8550, "timeout": 60}
```

Then `browser_navigate("http://localhost:8550/")` and **wait 4–5 s** for the Flutter
engine to boot before taking the first snapshot.

---

## 2. Enable semantics (once per page load)

After every `browser_navigate`, the page shows only an "Enable accessibility" button
that is outside the viewport (a direct click times out). Enable it via JS:

```js
// browser_evaluate:
() => { const el = document.querySelector('flt-semantics-placeholder'); if (el) el.click(); return 'enabled'; }
```

Only after this do `browser_snapshot` / `browser_click` / `browser_find` work against
the Flutter widget tree. **If a snapshot shows almost nothing, you forgot this step.**

---

## 3. PIN: setup, unlock, and the "values concatenate" trap

### The trap
`browser_type` / Playwright `fill()` does NOT clear a Flutter text field before typing.
If you `fill` the same field twice (or fill two fields with the same locator pattern),
values **concatenate**: typing `1234` into "Create PIN" then `1234` into "Confirm PIN"
produces `12341234` in the first field → "PINs do not match."

### Correct pattern — type each field independently via keyboard

**Set up a new PIN** (fresh state, no PIN yet):

```js
// browser_run_code_unsafe:
async (page) => {
  const pin1 = page.getByRole('textbox', { name: 'Create a PIN (4+ digits)' });
  const pin2 = page.getByRole('textbox', { name: 'Confirm PIN' });
  await pin1.click();
  await page.keyboard.press('Control+a');
  await page.keyboard.type('1234', { delay: 50 });
  await pin2.click();
  await page.keyboard.press('Control+a');
  await page.keyboard.type('1234', { delay: 50 });
  await page.waitForTimeout(200);
  await page.getByRole('button', { name: 'Set PIN' }).click();
  await page.waitForTimeout(800);
}
```

**Unlock** (PIN already set — the app shows "Enter PIN"):

```js
async (page) => {
  const pinField = page.getByRole('textbox', { name: 'Enter PIN' });
  await pinField.click();
  await page.keyboard.press('Control+a');
  await page.keyboard.type('1234', { delay: 50 });
  await page.waitForTimeout(200);
  await page.getByRole('button', { name: 'Unlock' }).click();
  await page.waitForTimeout(800);
}
```

The test PIN is **`1234`**. It is never stored by the app (only a scrypt salt + encrypted
verifier are); this PIN exists purely for local testing convenience.

---

## 4. Text fields in general (always use keyboard.type, never fill)

The same concatenation trap applies to **every** Flutter text field (amount, recipient
address, secret, etc.).

| ❌ Don't | ✅ Do |
|---|---|
| `browser_type(target, "0.001")` (uses `fill` under the hood) | Click field → `Ctrl+A` → `keyboard.type("0.001")` |
| `fill_form(fields=[...])` | One field at a time with the keyboard pattern |
| Reuse a field without clearing | Always `Ctrl+A` before typing to replace |

To **replace** an existing value: click the field → press `Control+a` → type the new text.

The `browser_run_code_unsafe` tool is the reliable way to do multi-step field fills:

```js
async (page) => {
  const tf = page.getByRole('textbox', { name: 'Amount' });
  await tf.click();
  await page.keyboard.press('Control+a');
  await page.keyboard.type('0.001', { delay: 30 });
}
```

---

## 5. Navigation — use the AppBar "More" action, not the navbar tab

The bottom navbar "More" tab (`tab` in the a11y tree) sometimes doesn't trigger
navigation (the tap lands on the wrong Flutter hit-target). The **AppBar "More" action
button** (top-right icon, appears as a `button` with `aria-label` "More" near the page
title) is reliable:

```
homepage snapshot → button "More" (the AppBar icon, NOT the navbar tab) → click
```

For hub items themselves (Address Book, Settings, etc.), `browser_click` on the button
ref from the snapshot works fine.

---

## 6. Dropdown — prefer localStorage; the overlay is hard to automate (see §6.1)

Flet's `Dropdown` (used for the experience-level selector, wallet pickers, etc.) renders
its popup menu as a **Flutter overlay**, not a DOM element. None of these open it:

- `browser_click` on the merged semantics button
- `page.mouse.click(x, y)` at the trigger coordinates
- DOM-level `pointerdown`/`pointerup`/`click` dispatched on `flt-glass-pane`
- Keyboard: focus + `Space` / `Enter` / `ArrowDown`
- `n.focus(); n.click()` on the FLT-SEMANTICS node

The merged Card+Dropdown+Text also becomes **one** a11y button, so Playwright can't
target the trigger separately from the description.

### Workaround: set the value via localStorage + new tab

Flet `shared_preferences` values are backed by `window.localStorage` on web. Set the
value directly (see §7 for the JSON-encoding detail), then open a **new browser tab** so
the app rebuilds its in-memory cache from the updated storage.

```js
// Set experience mode without touching the Dropdown:
() => {
  localStorage.setItem('flutter.ui.experience', '"pro"');
  localStorage.setItem('flutter.ui.dev_warning_seen', '"1"'); // skip one-time Dev warning
}
```

Then close the current tab and open a new one (`browser_tabs` → `close` → `new`).

> The Phase-3 Dropdown **change** handler (`on_select`) was verified end-to-end in the
> Phase-3 session via manual dispatch. For **mode-dependent** tests, the localStorage
> shortcut is faster and equally valid — it tests the same `get_experience` →
> `feature()` → render path.

### §6.1 — When you DO need to drive the Dropdown overlay (working recipe)

The popup **is** openable with a real pointer sequence on `flt-glass-pane`, but the
recipe is finicky — `page.mouse.click(x,y)`, `browser_click` on the merged node, and
bare DOM `click` all fail. What works (confirmed in the Phase-6 session for the new
dev-tool network/endpoint/commitment dropdowns): a paired `pointerdown`/`pointerup`
with an explicit `pointerId`, fired at the dropdown trigger's **centre**.

1. Get the trigger's box: `browser_snapshot(target=<dropdown ref>, boxes=true)` →
   `[box=x,y,w,h]`. Centre = `x + w/2`, `y + h/2`.
2. Dispatch the pair via `browser_run_code_unsafe`:

```js
async (page) => {
  const pane = page.locator('flt-glass-pane');
  const cx = <x + w/2>, cy = <y + h/2>;   // from the boxes:true snapshot
  await pane.dispatchEvent('pointerdown', { clientX: cx, clientY: cy, button: 'left', pointerId: 1 });
  await pane.dispatchEvent('pointerup',   { clientX: cx, clientY: cy, button: 'left', pointerId: 1 });
  await page.waitForTimeout(400);
  // The option buttons now appear in the next snapshot as button roles:
  return 'opened';
}
```

3. Click the desired option button from the fresh `browser_snapshot`
   (`page.getByRole('button', { name: 'devnet' })` etc.).

Without the **`pointerId: 1`** field the events are ignored. Use this when the test
must actually exercise a Dropdown change (e.g. picking devnet in the dev-only
inspectors); for everything else the §6 localStorage shortcut is still faster.

> **§6.1 scope caveat (Group 2 session):** this recipe was confirmed for the
> **standalone** dev-tool dropdowns (network / endpoint / commitment / method) in
> Phase 6. It does **NOT** reliably open the **experience-level selector** in
> Settings — that `Dropdown` is merged inside a `Card` with a sibling `Text`
> description, and `page.mouse.click` + paired `pointerdown`/`pointerup` (with
> `pointerId:1`) at the trigger centre, top-row, right-side, and lower-area all
> failed to open the overlay (the click hits the merged description node). For
> flipping experience mode, the §6/§9 localStorage + new-tab path is the **only**
> working route — but mind the two-tab warning in §7 Trap C.

---

## 7. shared_preferences on web — two traps

### Trap A: values are JSON-encoded
The Flutter shared_preferences **web** plugin stores every value as a JSON-serialised
string. So the app storing `"pro"` writes:

```
localStorage['flutter.ui.experience'] = '"pro"'   ← note the INNER quotes
```

A raw `localStorage.setItem('flutter.ui.experience', 'pro')` (without inner quotes) is
**silently ignored** — `contains_key` returns `true` but `get` fails to parse and
returns null, so the app falls back to the default.

| ❌ Wrong | ✅ Right |
|---|---|
| `localStorage.setItem('flutter.ui.experience', 'pro')` | `localStorage.setItem('flutter.ui.experience', '"pro"')` |
| `localStorage.setItem('flutter.theme_mode', 'LIGHT')` | `localStorage.setItem('flutter.theme_mode', '"LIGHT"')` |

**Verify the format** against an existing key before setting:

```js
() => localStorage.getItem('flutter.theme_mode')  // → '"LIGHT"' (with quotes)
```

### Trap B: the in-memory cache survives same-tab reload
Flet reads `shared_preferences` into a Dart Map **once at startup**. Within the same
browser tab, `location.reload()` and `page.goto(same_url)` do **not** rebuild this cache
— the app keeps returning the startup values even after you change `localStorage`.

| Action | Cache rebuilt? |
|---|---|
| `localStorage.setItem(...)` + `location.reload()` (same tab) | ❌ No |
| `localStorage.setItem(...)` + `page.goto(url)` (same tab) | ❌ No |
| `localStorage.setItem(...)` + **new tab** (`browser_tabs: new`) | ✅ Yes |
| `localStorage.clear()` + `location.reload()` (same tab) | ❌ No (still cached) |
| `localStorage.clear()` + **new tab** | ✅ Yes |

> Note from the progress doc: the original guidance ("`localStorage.clear()` +
> `location.reload()` rebuilds the cache") was found to be **unreliable** in practice.
> **Always open a new tab** for state changes to take effect.

### Trap C: two tabs to the same backend throw a Dart type-cast error
`flet run` serves **one** app session. If you open a second browser tab to the same
port while the first tab is still connected, the new tab frequently renders a red
Flutter error instead of the app:

```
The application encountered an error:
Type 'minified:Class2' is not a subtype of type 'minified:Class5696?' in type cast
```

This is a Flutter-web session/state conflict (not a JS console error, not a Python
error), and it blocks the very localStorage + new-tab workaround §6/§9 rely on. The
fix: **close the old tab first** (`browser_tabs` → `close` index 0), THEN open the new
one. If it has already fired, the only reliable recovery is to **restart the backend**
(kill the `flet run` process, start fresh on a free port) and re-seed localStorage on
the single tab. Observed in the Group 2 session while switching to Developer mode.

---

## 8. Resetting state for a clean test

To start from scratch (no PIN, no wallets, default Simple mode):

```js
// browser_evaluate:
() => { localStorage.clear(); }
```

Then `browser_tabs` → `close` → `new` → navigate → wait 5 s → enable semantics.

The PIN salt/verifier (`flutter.security.pin_salt`, `flutter.security.pin_verifier`)
live in localStorage — clearing it forces the "Set up a PIN" dialog on the next tab.

---

## 9. Setting the experience mode (cheat sheet)

```js
// Simple (default — also what you get with no key):
localStorage.setItem('flutter.ui.experience', '"simple"');

// Pro:
localStorage.setItem('flutter.ui.experience', '"pro"');

// Developer (skip the one-time warning):
localStorage.setItem('flutter.ui.experience', '"developer"');
localStorage.setItem('flutter.ui.dev_warning_seen', '"1"');
```

After setting, **always open a new tab** for the value to take effect (§7 Trap B).

To **read** the current persisted value (for assertions):
```js
() => localStorage.getItem('flutter.ui.experience')  // → '"pro"' (JSON-encoded)
```

---

## 10. Quick checklist before any UI test

1. App started via `background_process`, readiness probe on port 8550.
2. `browser_navigate("http://localhost:8550/")` → **wait 5 s**.
3. Enable semantics: `flt-semantics-placeholder` click (§2).
4. PIN: setup or unlock with the keyboard pattern (§3).
5. Navigate via the AppBar "More" button, not the navbar tab (§5).
6. Fill text fields with `click → Ctrl+A → keyboard.type` (§4).
7. For mode-dependent tests: set localStorage JSON-encoded + new tab (§6–§9).
8. To actually drive a Dropdown change: the pointer-`pointerId` recipe in §6.1.
9. Asserting on-screen output text? It's canvas-drawn — assert on rendered controls or
   re-run the logic headlessly (§12).
10. Check console: `browser_console_messages(level="error")` → expect 0 errors.

---

## 11. What does NOT work (don't waste time retrying)

- `fill` / `fill_form` on Flutter text fields (values concatenate — §3, §4).
- Opening a Flet `Dropdown` popup via `browser_click` / `page.mouse.click` / bare DOM
  `click` (§6, §6.1 — use the pointer-`pointerId` recipe there instead).
- Opening the **experience-level** Settings `Dropdown` at all (merged Card+Text —
  §6.1 scope caveat; use localStorage + new tab instead, §6/§9, and close the old tab
  first per §7 Trap C).
- Same-tab `location.reload()` to refresh `shared_preferences` (§7 Trap B).
- Two tabs open to the same `flet run` port at once (new tab throws a Dart type-cast
  error — §7 Trap C; close the old tab before opening a new one).
- Deep-linking to a sub-route by URL (`browser_navigate("…/sim-page")`) to land on a
  non-home view on a fresh/reloaded session: Flet boots to **home** and the URL route
  does not populate `page.views` with the sub-view. Reach sub-routes **in-app**
  (AppBar "More" → hub → item) or via an in-app `push_route`, not by direct URL.
- Clicking the "Enable accessibility" button directly (it's off-viewport — §2).
- Clicking the navbar "More" tab (unreliable — §5).
- `browser_click` before enabling semantics (snapshot is empty — §2).

---

## 12. CanvasKit draws text on the canvas — it is NOT in the DOM

The Flutter web **CanvasKit** renderer paints `Text` widgets as glyphs on the
`<canvas>`; the DOM `flt-semantics` overlay carries the a11y label, not the body text.
Consequences when verifying output-heavy screens (balance rows, history, the dev-only
Simulation/RPC inspectors):

- `browser_find` / `page.getByText(...)` / DOM `textContent` walks return **nothing**
  for the drawn text — you'll get "No matches" even though the text is clearly visible
  in a screenshot.
- `disabled` selectable text boxes (`textbox [disabled] [ref=…]`) appear in the a11y
  snapshot but their **value string is not inline** in the snapshot either.
- The `flt-semantics` host's `aria-label`/`aria-valuetext` only expose input-field
  labels, not `Text` content.

**Reliable verification patterns for output text:**
1. Assert on **what rendered** structurally — did the expected *controls* appear?
   (e.g. a "Copy response"/"Copy raw JSON" button + N `textbox [disabled]` rows means
   the handler ran and produced output; an `_sim_row("Error", ...)` path instead
   renders a single red row). Success vs. failure branches render different control
   sets, so the control topology is a sound oracle.
2. Test the **business logic headlessly** with `PYTHONPATH=src venv/bin/python` to read
   the actual values (e.g. the exact `analyze_transaction` deltas, the `getBalance`
   lamports). The UI handler is a thin wrapper around the same function.
3. `browser_take_screenshot` only helps if a human (or image-capable model) can view it
   — the canvas pixels are not searchable text.

This is why the dev-tool inspector tests (Phase 6) confirm success via the rendered
control set + a headless re-run of the same RPC/sim call, not by reading the on-screen
numbers.

## 13. Headless testing of extracted `ui/` components (Phase 7 refactor)

Phase 7 moves closures out of `async def main(page)` into `src/ui/` modules whose
functions take an `AppContext` (`ctx`) first arg. The priority-fee pilot showed these
non-obvious flet behaviours when testing an extracted component **headlessly** (no
browser, no Flutter session). Use this approach for every future extracted group — it
exercises the real builder code (with `ctx`) far more reliably than driving the
re-built control through Flutter automation.

### (1) `flet.Page.update` is NOT a coroutine
`inspect.iscoroutinefunction(flet.Page.update)` → **False** in this flet version. The
legacy code (and `ctx.safe_update()`) calls `page.update()` **without await**, wrapped in
`try/except`. That is correct, not a bug. When mocking the page for a headless test,
make `update()` a **plain sync method**, not `async def` — otherwise you get a
`RuntimeWarning: coroutine ... was never awaited` and your `update_calls` counter never
increments.

### (2) `ElevatedButton("text")` stores the label in `.content`, not `.text`
```python
b = flet.ElevatedButton("Auto")
b.text      # -> None   (or absent)
b.content   # -> 'Auto'  (a plain `str`, NOT a `flet.Text` control)
```
When you need to find/identify a built button headlessly, read
`isinstance(c.content, str)` first, then fall back to
`getattr(c, "text", None)`. `flet.Text` controls store their string in
`.value`, not `.text` either. So a generic child-label walker must try
`content` (if `str`) → `content.value` (if `flet.Text`) → `text` → `value`.
`TextButton("x")` behaves the same way as `ElevatedButton`.

A reusable button-lookup helper (matches by substring across all three
label locations, used by `tests/test_security_gate_ui.py`):
```python
def find_button(dlg, text):
    for c in (dlg.actions or []):
        label = ""
        content = getattr(c, "content", None)
        if isinstance(content, str):
            label = content
        elif isinstance(content, flet.Text):
            label = content.value or ""
        elif getattr(c, "text", None):
            label = c.text
        if text in str(label):
            return c
    return None
```

### (3) `on_click` / `on_change` ARE readable outside a live session
**Updated for flet 0.82.2** — the older claim ("flet stores `on_click` in an
internal registry so it reads as `None` outside a live session") is no longer
true. When you pass `on_click=fn` / `on_change=fn` to a control constructor,
the attribute on the built object **is** the handler you passed, readable
headlessly (`b.on_click is fn` → `True`). Verified for `ElevatedButton`,
`TextButton`, `TextField.on_change`, `TextField.on_submit`.

**Implication:** a headless test can drive an embedded handler directly —
pull `set_btn.on_click` / `unlock_btn.on_click` / `tf.on_submit` off the
built control and `asyncio.run(handler(None))`. This is the basis for the
`test_security_gate_ui.py` tests that drive the PIN-gate's `confirm` /
`do_unlock` handlers directly (the dialogs are not in a real flet session,
but the handlers mutate `ctx.session` / `shared_preferences` like they
would in production). Pattern:
```python
asyncio.run(sg.show_setup_dialog(ctx))        # builds the dialog
set_btn = find_button(dlg, "Set PIN")
asyncio.run(set_btn.on_click(None))           # invoke the embedded `confirm`
assert ctx.session["unlocked"] is True
```
**Caveat:** some controls (e.g. `Dropdown.on_change`) historically had a
different registration path — if `c.on_change` reads as `None` for a
specific control type, treat that control type as the exception and fall
back to Playwright for it; do not assume all controls behave the same.

### (4) Reusable recipe — assert construction of an extracted component
```python
# workdir = <repo>/src ;  interpreter = <repo>/venv/bin/python
import asyncio
from ui.context import AppContext
from ui.components.priority_fee import make_priority_fee_block

class MockSP:
    def __init__(self, mode): self.mode = mode
    async def contains_key(self, k): return k == "ui.experience"
    async def get(self, k): return self.mode
class MockPage:
    def __init__(self, mode):
        self.shared_preferences = MockSP(mode); self.update_calls = 0
    def update(self): self.update_calls += 1          # sync, like real flet

def label(c):  # flet stores button text in .content, Text in .value
    return getattr(c, "content", None) or getattr(c, "text", None) or getattr(c, "value", None)

async def main():
    ctx = AppContext(page=MockPage("developer"),
                     session={"unlocked": False, "key": None})
    # stub any slow RPC the builder awaits, so the test is fast/deterministic:
    import ui.components.priority_fee as pf
    async def _fl(acct, net): return {'low':1_000,'medium':5_000,'high':25_000,'max':25_000}
    pf.get_priority_fee_levels = _fl
    block, state = await make_priority_fee_block(ctx, "https://api.devnet.solana.com", "AuPj..DirWz", 2000)
    assert block.visible is True
    assert ctx.page.update_calls >= 1                 # ctx.safe_update() routed to page.update()
    assert state['get']() == 0
asyncio.run(main())
```

### (5) `AppContext` wraps `session` by reference — assert it
When a group's extracted function starts touching `ctx.session`, verify the
"by-reference" contract so the migration can't accidentally copy state:
```python
sess = {"unlocked": False, "key": None}
ctx = AppContext(page=None, session=sess)
assert ctx.session is sess                          # same object, not a copy
sess["unlocked"] = True; sess["key"] = b"x"
assert ctx.is_unlocked() is True                    # sees the live mutation
```

### (6) Per-session state goes to `ctx.session`, NEVER module-level
**The rule:** any mutable state that was a *closure variable inside `main()`* is
**per-session** (because `flet.run(main)` calls `main(page)` fresh per connected
client in web mode). When you lift that closure into a `ui/` module, you MUST move
the state to `ctx.session` — a module-level variable is **per-process** and would
bleed one client's state across sessions.

**Concrete case (Phase 7, Group 1 — address book):** the original
`_poisoning_confirmed` was a `set` closure in `main()`. Naively lifting it to a
module-level `_POISONING_CONFIRMED: set = set()` made it per-process — a user who
confirmed one risky address in session A would never be re-prompted in session B.
Found by `/review uncommitted`; fixed to:
```python
# inside maybe_block_for_poisoning(ctx, ...):
confirmed = ctx.session.setdefault("_poisoning_confirmed", set())
if res["normalized"] and res["normalized"] in confirmed:
    return True
```
**Headless isolation test (the canonical assertion):**
```python
ctxA = AppContext(page=MockPage(), session={"unlocked": True, "key": b"k"})
# ... call that adds to ctxA.session["_poisoning_confirmed"] ...
ctxB = AppContext(page=MockPage(), session={"unlocked": True, "key": b"k"})  # fresh
assert <gate re-blocks in ctxB>          # B must NOT inherit A's confirmation
assert "_poisoning_confirmed" not in ctxB.session
```
Default the key with `setdefault` so the first read in a fresh session doesn't
`KeyError`, and never assume it exists when constructing `ctx`.

### (7) Extracted view builders read shared chrome from `ctx.controls`
Group 2 (dev tools) introduced **view builders** — functions that return a `flet.View`
(`build_sim_page(ctx)` etc.). A `flet.View`'s AppBar leading back button and
`navigation_bar` need the shared `view_pop` handler and `navbar` control. Rather than
pass them as args, `main()` registers them in `ctx.controls` during bootstrap:
```python
ctx.controls["navbar"]   = navbar           # right after navbar = flet.NavigationBar(...)
ctx.controls["view_pop"] = view_pop         # right after async def view_pop
ctx.controls["el_<name>_page"] = el_<name>_page   # the shared holder Column (enter pattern)
```
and the builder reads `ctx.controls["view_pop"]` / `["navbar"]`. So a headless build
of such a view MUST seed those three registry keys before calling the builder:
```python
ctx = AppContext(page=MockPage(...), session={...})
ctx.controls["navbar"] = flet.NavigationBar()
ctx.controls["view_pop"] = lambda v: None
ctx.controls["el_rawkey_page"] = flet.Column()
view = build_sim_page(ctx)          # or build_rpc_page / build_rawkey_page
assert view.route == "sim-page"
assert view.navigation_bar is ctx.controls["navbar"]
```
Group 2 introduced no per-session state (sim/rpc outputs are transient controls, rawkey
reveal is stateless), so no `ctx.session` migration was needed — but check each future
group for closure state per rule (6).

### (8) Cheap proof that an extracted builder ran in the live app
You don't always need Playwright to confirm an extracted `build_*` executed at
bootstrap. The **dev-server stderr** shows flet deprecation warnings tagged with the
source file:line of the offending control constructor. If you see
`src/ui/components/devtools.py:217: ... ElevatedButton is deprecated`, that line only
ran if `build_sim_page(ctx)` was actually called during `main()` startup. So after an
extraction, scan the `background_process` logs for your new module's filename — its
presence is a free, no-Playwright bootstrap-execution proof. (Combine with the §13
headless build for construction correctness.)

### (9) In `enter`-style pages, buttons are usually nested in `Row` — not direct children
The `enter`-style rebuilder pattern (`nft_enter(ctx, …)` / `lst_enter(ctx)` /
`addressbook_enter(ctx)` / `rawkey_enter(ctx)` — Group 1/2/3) appends its controls to a
shared holder Column (`ctx.controls["el_*_page"]`), and most interactive controls are
wrapped in `flet.Row([control], alignment=…)` for centering. So a headless assertion
like `any(isinstance(c, flet.ElevatedButton) for c in col.controls)` **fails** even though
the button is correctly built — it lives at `col.controls[3].controls[0]`, not at the top
level. Walk one level into the `Row`s when locating a built control, or assert on
`col.controls[i]` by index (the order is deterministic for these pages). Group 3 hit this
with the "Load NFTs" button and the Get Quote / Stake SOL / Refresh Positions buttons.

### (10) Outbound navigation to a not-yet-migrated page → inject a fake callback
When an extracted `enter` function needs to navigate to a page still in `main.py`, it
takes that `main()` closure as an explicit argument (Group 3: `nft_enter(ctx,
open_spl_page)`, where `open_spl_page` is `_open_spl_token_page`). To unit-test the
branch that triggers the navigation (e.g. the NFT "Send NFT" action) without importing
`main.py`, pass a capturing fake:
```python
captured = {}
async def fake_open_spl(data): captured["data"] = data
await nft_enter(ctx, fake_open_spl)
# ...then assert the spl_data shape captured["data"] would receive — must be
# byte-identical to what main.py built inline (the transfer page reads it by index).
```
This also documents the data-dict contract between the extracted module and the
not-yet-migrated page, so a future group moving that page knows the exact shape to keep.

### (11) Relay / async-callback-driven components — monkeypatch the lifecycle fn
Group 4 (WalletConnect) introduced the first extracted module whose handlers
are **fired by a long-lived per-session object's own async loop**, not by a flet
`on_click`. The `WalletConnectClient` is constructed once in `_ensure_client(ctx)`
with 4 callbacks (`signer_resolver` / `on_proposal` / `on_request` /
`on_session`); the client then invokes them from its relay WebSocket loop at any
time.

Three consequences:
1. **Those callbacks can't be nested closures inside `build_wc_page`** — the view
   builder returns before the relay ever connects, so the closures wouldn't be in
   scope when the client fires them. Make them **module-level `(ctx, ...)`
   coroutines** and wire them in the constructor as thin `lambda ...: _on_X(ctx,
   ...)` adapters. This gives the per-session object access to `ctx` without it
   holding a reference itself:
   ```python
   client = WalletConnectClient(
       pid, seed,
       signer_resolver=lambda acct: _resolve_signer(ctx, acct),
       on_proposal=lambda proposal: _on_proposal(ctx, proposal),
       on_request=lambda sess, req, prev: _on_request(ctx, sess, req, prev),
       on_session=lambda evt, sess: _on_session(ctx, evt, sess),
   )
   ```
   **Gotcha:** forward ALL the callback args (don't drop one thinking it's unused
   — `on_request(session, request, preview)` uses `session` for the account list
   even though the legacy code read `request`/`preview` first; a `lambda req, prev:
   _on_request(ctx, req, prev)` would silently drop the accounts and break
   signer resolution).
2. **The per-session client itself goes to `ctx.session["_wc_state"]`**, never
   module level — same rule as §(6), restated for a stateful *object* (a
   module-level client would bleed one browser's relay session across connected
   clients in web mode).
3. **Don't drive a real network connection from Playwright.** `_ensure_client`
   would try `wss://relay.walletconnect.com` with whatever projectId is saved
   (403 on a placeholder). To verify the **handler logic** (invalid-URI rejection,
   pair-failed dialog, no-projectId prompt) headlessly, **monkeypatch the
   lifecycle function** to return a fake client instead of risking a Playwright
   hang:
   ```python
   class FakeClient:
       async def pair(self, uri): raise RuntimeError("would-pair")
   async def fake_ensure(ctx):
       wc._wc_state(ctx)["client"] = FakeClient()
       return wc._wc_state(ctx)["client"]
   wc._ensure_client = fake_ensure
   # now wc_connect_click(ctx, None) with a valid URI → "Pair failed: …" dialog,
   # without touching the network.
   ```
   The authoritative check for the relay *protocol* itself stays in the offline
   mock-relay suite (`tests/test_wc2_integration.py`); Playwright only proves the
   page renders + the static Save/Connect handlers fire.

Also note: `flet.Text(value, selectable=True)` renders in the a11y snapshot as a
**disabled textbox** (not a text node), so assert on it via `browser_snapshot`
text search, not by walking for a `Text` role.

### (12) Async `(ctx, e)` handlers wired from main.py — NEVER use `lambda`
Group 5 (transfer screens) introduced the first extracted module whose
**async** `(ctx, e)` click handlers are wired into flet `on_click` slots from
the *not-yet-migrated* balance screen still living in `main.py`. The obvious
wiring is wrong:

```python
# BROKEN — the lambda silently drops the coroutine
on_click=lambda ev: go_to_token_page_click(ctx, ev)
```

`go_to_token_page_click` is an `async def`, so the lambda returns a coroutine
object. But the lambda itself is a *sync* function, and **flet only `await`s an
`on_click` it detects as a coroutine function** (`inspect.iscoroutinefunction`).
A sync lambda returning a coroutine is called, the coroutine is dropped on the
floor, and the handler silently never runs.

**The only symptom** is a single line in the **server logs** (not the browser
console — Playwright shows 0 console errors):
```
RuntimeWarning: coroutine 'go_to_token_page_click' was never awaited
```
In a Playwright session this manifests as "the button highlights but the page
never navigates" — easy to misdiagnose as a click-target bug (which is how it
was first spotted).

**Fix — always wrap with a named `async def` adapter closure** defined inside
`main()` so it captures `ctx`:
```python
async def on_go_to_token_page(e): await go_to_token_page_click(ctx, e)
async def on_go_to_spl_token_page(e): await go_to_spl_token_page_click(ctx, e)
async def on_spl_arrow_drop_down(e): await spl_token_arrow_drop_down_click(ctx, e)
async def on_request_airdrop(e): await request_airdrop_click(ctx, e)
# ...then in the balance-screen button builders:
on_click=on_go_to_token_page
```

**When `lambda` IS fine:** when the outer caller is itself an `async def` that
**`await`s the lambda's return value directly** (not via flet's on_click
machinery). Two cases in the current tree:
- The arrow-drop toggle inside the *async* `spl_token_arrow_drop_down_click`
  handler: `on_click=lambda ev: spl_token_arrow_drop_up_click(ctx, ev)` — the
  outer async handler is what later awaits the result, so the coroutine is not
  lost.
- The NFT → SPL-page hand-off: `nft_enter(ctx, lambda data:
  open_spl_token_page(ctx, data))` — `nft_enter`'s async `_send` closure
  `await open_spl_page(spl_data)` directly.

This is now **migration-contract rule #7** for every future Phase-7 group
(see `AGENTS.md` → "Session 2026-07-17 (UI reorganization — Phase 7)" →
"Rules that apply to EVERY future group").

### (13) "Build-once-at-bootstrap" pages: persist form fields across navigations
Group 6a (wallet create/recover/add) introduced a third view-builder pattern,
distinct from `enter`-style rebuild (Group 1/2/3) and static views (Group 2
devtools):

```python
async def build_wallet_pages(ctx) -> tuple:
    # form TextFields created ONCE here
    input_wallet_name = flet.TextField(label="Wallet Name", ...)
    txt_wallet_name = flet.TextField()  # display-only result field
    ...
    # save/clear/create handlers close over the fields above
    async def generate_new_solana_wallet_card_save_button_clicked(e):
        ...
        create_wallet_page.controls.remove(generate_new_solana_wallet_card)
    ...
    # View defs bind the fields; success/error cards live as siblings
    create_wallet_page = flet.View(route="create-wallet-page", ..., controls=[...])
    return create_wallet_page, recover_wallet_page, add_wallet_address_page
```

Three implications:
1. **The form fields MUST be created once at bootstrap**, not on each visit.
   The legacy behaviour (a flet quirk AGENTS.md documents as "Form fields are
   global objects — values persist across page navigations") is *load-bearing*:
   users expect the Wallet Name they typed to still be there if they navigate
   away and back. There is **no `wallet_create_enter` hook** (unlike
   `nft_enter`/`lst_enter`/`addressbook_enter`) — `route_change` just appends
   the view returned at bootstrap. If you rebuild on each visit, you wipe the
   user's input.
2. **The success + error cards must live as siblings of the view defs** (in
   the same closure scope). The handlers do
   `create_wallet_page.controls.remove(generate_new_solana_wallet_card)` —
   they need to reference both the card object and the view object by closure
   capture. Don't try to "clean this up" by moving the cards out of the
   builder; the structure is intentional.
3. **State-derived persistence (PIN/Fernet) → `ctx.encrypt_for_storage(value)`.**
   The save handlers in this group are the first extracted module that
   *persists wallet records*. The legacy `encrypt_for_storage(value)` closure
   in `main()` is now `AppContext.encrypt_for_storage(value)` (locked →
   passthrough; unlocked → `encrypt_wallet_secrets(value, session["key"])`).
   This is **migration-contract rule #8** — any future extracted module that
   persists wallets uses `ctx.encrypt_for_storage(value)`, not
   `encrypt_wallet_secrets` directly. Headless test:
   ```python
   salt = make_salt(); key = derive_key("1234", salt)
   ctx = make_ctx(MockPage(), unlocked=True, key=key)
   out = ctx.encrypt_for_storage(record)
   assert out.get(WALLET_ENCRYPTED_FIELD) is True
   assert decrypt_wallet_secrets(out, key)["private_key_hex"] == record["private_key_hex"]
   ```

**Watch-only marker preservation:** `WATCH_ONLY_FIELD` is **not** a secret, so
it survives both the locked-passthrough and the unlocked-encryption paths of
`ctx.encrypt_for_storage`. The add-address save handler sets
`value[WATCH_ONLY_FIELD] = True` *before* calling `ctx.encrypt_for_storage`,
and the wallet-list render reads it back without decrypting. Headless test
both paths explicitly.

**Review-fix lesson (Group 6a):** a verbatim move can surface pre-existing
bugs as new-file findings. `error_add_address_solana_wallet_card` displayed
`txt_recover_error` (a copy-paste typo from the original `main.py`); the
`/review` flagged it as a WARNING even though it was pre-existing, because
the bug now lives at a specific line in the new file. Fixing such surfaced
bugs as part of the move's review-fix commit is fine (it's a 1-line change
in a file you just created), but call it out clearly in the commit message.

### (14) Group 6e — `flet.Row.parent` has no setter; mock the parent chain with plain attribute containers
Group 6e (balance + history + address page + wallet cards) migrated the two
handlers that read the user's network selection via the (fragile) positional
chain `e.control.parent.parent.controls[-3].controls[0].controls[N].value`.
Headlessly exercising them requires building a fake event whose `.control`
walks that chain. **Don't try to use real flet controls for the parent chain
— `flet.Row.parent` (and every other `BaseControl.parent`) is a read-only
property with no setter, so `row.parent = col` raises `AttributeError`.**

The handlers only read `.value` (on the leaf checkboxes), `.controls` (on the
Row/Column containers), `.data` / `.disabled` (on the button itself). Plain
attribute containers are sufficient:

```python
class _Checkbox:
    def __init__(self, v): self.value = v

class _Box:
    def __init__(self, controls): self.controls = controls

class _Row:
    def __init__(self, controls): self.controls = controls

def make_balance_e(wallet, network_values=(True, False, False)):
    checkboxes = [_Checkbox(v) for v in network_values]
    network_col = _Box(checkboxes)
    network_row = _Row([network_col])
    # Pad so controls[-3] resolves to network_row.
    parent_column = _Box([object(), object(), network_row, object(), object()])
    button_row = _Box([])
    class _Ctl:
        disabled = False
        data = wallet
        parent = button_row
    class _Ev:
        control = _Ctl()
    button_row.parent = parent_column   # ← legal on a plain class; illegal on flet.Row
    return _Ev()
```

**After Group 6e's review-fix**, both handlers (`get_history_button_click` +
`get_balance_button_click`) call the shared `_collect_selected_networks(e,
with_names=False)` helper, so a future test only needs to drive one function
to cover the network-read path.

**Sibling lesson — the broken-lambda bug class is broader than §12 implied.**
Group 6e's review surfaced a second instance: the address-page "Copy Address"
button was wired with `on_click=lambda e: page.clipboard.set(addr)`. Since
`page.clipboard.set` is `async def`, the lambda returns a coroutine that
flet's `__fire_event` silently drops (it only `await`s handlers for which
`inspect.iscoroutinefunction` is True — and a plain lambda never is). The
user-facing symptom is "click the icon, nothing happens, no error anywhere."
**Rule of thumb: any `lambda e: <async_call>` in a flet `on_click=` slot is
broken.** Replace with a named `async def adapter(_ev): await <async_call>`
defined inside the surrounding async function. (`functools.partial(async_fn,
ctx)` also works — `inspect.iscoroutinefunction(partial)` returns True — but
named adapters are the established convention.)

Several pre-existing broken lambdas remain in `ui/components/transfer.py`
(Group 5 module — the arrow-drop toggle, contact picker, save-contact, etc.).
They are tracked as a follow-up; until they're fixed, those sub-paths are
silently inert.

### (15) Group 6f — migrating a build-once-at-bootstrap page to `enter`-rebuild as a latent-bug fix
Group 6f (dev storage page) hit a page-shape decision that's the inverse of
§13.(13): the legacy page was **build-once-at-bootstrap** with a destructive
action (Delete), and the migration to the `enter`-style rebuild pattern
naturally fixed a latent bug.

**The latent bug:** the legacy `dev_storage_page` View was constructed once
at bootstrap with `controls=[Text, await dev_tools_storage_list()]`. After a
Delete, the handler called `shared_preferences.remove(key)` + `page.update()`
+ showed a success dialog — but the ListView was the same object built at
bootstrap, so the deleted entry stayed visible until full app restart.
`page.update()` re-rendered the unchanged ListView; the user saw "deleted"
but the row didn't disappear.

**The fix:** migrate the page to the `enter`-style rebuild pattern (same as
`addressbook_enter` / `rawkey_enter` / `nft_enter` / `lst_enter` / `wc_enter`
/ `more_enter` / `settings_enter`). The View becomes a thin shell binding a
shared `ctx.controls["el_dev_storage_page"]` Column; `dev_storage_enter(ctx)`
rebuilds the ListView on every visit. `_dev_storage_delete_click(ctx, key)`
ends with `await dev_storage_enter(ctx)` so the list refreshes immediately.

**Decision rule — build-once vs `enter`-rebuild:**
- **Build-once-at-bootstrap** (§13.(13)) when the page holds **user input
  state** that must survive navigation (form TextFields). Example: wallet
  create/recover/add pages.
- **`enter`-rebuild** when the page is **read-only or has a destructive
  action** (delete, edit-in-place). Rebuilding on each visit guarantees the
  rendered state matches storage after any mutation. Example: dev storage,
  address book, raw keys, NFT gallery, Liquid staking, More hub, Settings.

If a legacy page is build-once but has a destructive action, **always migrate
to `enter`-rebuild** — the build-once + destructive combination is the latent
bug pattern. Call it out in the commit message (it's a behaviour change, not
just a move).

**End-to-end verification of the refresh:** Playwright showed the list going
7→6 entries immediately after Delete + the success dialog. The headless test
asserts the same: `_dev_storage_delete_click` reduces `find_all(lv, …)` row
count by exactly 1 (the rebuild-after-delete invariant).

**Minor testing tip — recursive `find_all` for deeper nesting.** §13.(9) says
"walk one level into the Rows" for the `enter`-style pages where buttons are
wrapped in a `Row`. The dev storage page nests one level deeper
(`ListView → Row → [ElevatedButton, Text]`), so a one-level walk misses the
buttons. A small recursive walker handles arbitrary depth:
```python
def _walk(c, pred, out):
    if pred(c): out.append(c)
    for attr in ("controls", "content"):
        child = getattr(c, attr, None)
        if child is None: continue
        if isinstance(child, list):
            for x in child: _walk(x, pred, out)
        else:
            _walk(child, pred, out)

def find_all(root, pred):
    out = []
    for c in (getattr(root, "controls", None) or []):
        _walk(c, pred, out)
    return out
```
Use this instead of `[c for c in col.controls if …]` whenever the target
control might be nested more than one level deep.

### (16) Group 6g — testing the orchestrator (`build_app`) headlessly
Group 6g (final orchestrator) is the inverse of every other group: instead of
testing one extracted component, it tests `build_app(page)` — the function
that *owns* the `ctx`, registers all shared controls, wires the navbar /
`view_pop` / `route_change`, builds every View, and runs the bootstrap tail
(`auto_lock_watcher` + `refresh_lock_state`). Three gotchas:

**(a) The `auto_lock_watcher(ctx)` background task loops forever.**
`build_app` starts it via `asyncio.create_task(auto_lock_watcher(ctx))`. If
you `asyncio.run(build_app(page))` in a test without patching it, the task
stays pending and the test's event loop may warn or hang. **Patch it on
`ui.app.auto_lock_watcher`** (the name in `app.py`'s namespace — NOT
`ui.security_gate.auto_lock_watcher`) with a no-op coroutine:
```python
import ui.app as app_mod

def _no_op_watcher(ctx):
    return asyncio.sleep(0)  # completes immediately

async def _build_app_async(page):
    saved = app_mod.auto_lock_watcher
    app_mod.auto_lock_watcher = _no_op_watcher
    try:
        await app_mod.build_app(page)
    finally:
        app_mod.auto_lock_watcher = saved
```

**(b) `refresh_lock_state(ctx)` shows a dialog at bootstrap.** When no PIN is
stored, `build_app`'s last line calls `refresh_lock_state(ctx)` which pushes
the PIN-setup dialog via `page.show_dialog(dlg)`. The `MockPage` must provide
`show_dialog` (capture the dialog in a list) + `update` (sync — NOT a
coroutine, see §13.(1)). After `await build_app(page)`, assert
`len(page.dialogs_shown) >= 1` to confirm the PIN gate ran.

**(c) Capturing the `ctx` to assert on `ctx.controls`.** `build_app` creates
`ctx = AppContext(...)` as a local — there's no return value. To assert on
`ctx.controls["el_*"]` / `["navbar"]` / `["view_pop"]` / `["csv_file_picker"]`
+ the PIN constants + session state, **spy on `AppContext.__init__`**:
```python
from ui.context import AppContext
captured = {}
real_init = AppContext.__init__
def spy_init(self, *a, **kw):
    real_init(self, *a, **kw)
    captured["ctx"] = self
AppContext.__init__ = spy_init
try:
    asyncio.run(_build_app_async(page))
finally:
    AppContext.__init__ = real_init
ctx = captured["ctx"]
```
Then assert: all 10 `el_*` Columns are fresh distinct `flet.Column()` objects,
`csv_file_picker` is a `flet.FilePicker`, `view_pop` is callable, `navbar` is
a `NavigationBar`, `ctx.pin_salt_key == "security.pin_salt"`,
`ctx.session["unlocked"] is False`, etc.

**Driving the route dispatcher** (`route_change` is a nested closure, so you
can't import it directly): after `await build_app(page)`, the dispatcher is
wired as `page.on_route_change`. Set `page.route` to the target, clear
`page.views`, call `await page.on_route_change(None)`, then assert
`len(page.views) == 2 and page.views[1].route == expected`. Similarly
`page.on_view_pop(None)` exercises the back-nav handler. See
`tests/test_app_ui.py` for the full 113-check suite.


