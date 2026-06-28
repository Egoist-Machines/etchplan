"""Tests for the compiled-routine AST allowlist (the code-routine safety guard)."""

from __future__ import annotations

from etchplan_validator.code_safety import validate_routine_source

# A realistic distilled routine (shape of the read-aggregation tasks): auth, paginate,
# fetch, sort, submit, only apis.* calls, comprehensions, and safe builtins.
GOOD_ROUTINE = """
profile = apis.supervisor.show_profile()
creds = apis.supervisor.show_account_passwords()
password = [c['password'] for c in creds if c['account_name'] == 'spotify'][0]
token = apis.spotify.login(username=profile['email'], password=password)['access_token']
playlists = []
for i in range(20):
    page = apis.spotify.show_playlist_library(access_token=token, page_index=i, page_limit=20)
    if not page:
        break
    playlists += page
song_ids = sorted(set(sid for pl in playlists for sid in pl['song_ids']))
songs = [apis.spotify.show_song(song_id=sid) for sid in song_ids]
best = sorted(songs, key=lambda s: s['like_count'], reverse=True)[0]
apis.supervisor.complete_task(answer=best['title'])
"""


def test_clean_api_routine_passes() -> None:
    """A routine using only apis.* + safe control flow + comprehensions is accepted."""
    assert validate_routine_source(GOOD_ROUTINE) == []


def test_safe_imports_allowed_dangerous_rejected() -> None:
    """json/itertools are fine; os/subprocess/socket are rejected."""
    assert validate_routine_source("import json\nx = json.dumps({'a': 1})\n") == []
    assert "forbidden_import: os" in validate_routine_source("import os\nos.system('x')\n")
    assert "forbidden_import: subprocess" in validate_routine_source("import subprocess\n")
    assert "forbidden_import: socket" in validate_routine_source("from socket import socket\n")


def test_re_compile_allowed_but_builtin_compile_rejected() -> None:
    """`re.compile` (compiles a regex) is safe and must pass; the builtin `compile` (compiles Python)
    stays rejected. Unblocks distilled routines that use regex compilation (e.g. WebArena page.* routines)."""
    assert validate_routine_source("import re\nrx = re.compile('abc')\nm = rx.search('xabcy')\n") == []
    assert "forbidden_call: compile" in validate_routine_source("c = compile('1+1', '<s>', 'eval')\n")


def test_exec_eval_open_rejected() -> None:
    """Code-execution and file primitives are rejected as call targets."""
    assert "forbidden_call: exec" in validate_routine_source("exec('x=1')")
    assert "forbidden_call: eval" in validate_routine_source("eval('1+1')")
    assert "forbidden_call: open" in validate_routine_source("open('/etc/passwd')")
    assert "forbidden_call: __import__" in validate_routine_source("__import__('os')")


def test_interception_injection_methods_rejected_but_inpage_js_allowed() -> None:
    """Network-interception / script-injection / host-binding methods are rejected as call targets on ANY
    receiver, they're never needed to navigate or extract. In-page JS (page.evaluate / eval_on_selector_all)
    is intentionally ALLOWED: distilled WebArena extraction routines rely on it, and blocking it rejected the
    working reddit routine (measured). Same-origin navigation is enforced at runtime by _SafePage instead."""
    assert "forbidden_call: route" in validate_routine_source("page.route('**/*', handler)")
    assert "forbidden_call: add_init_script" in validate_routine_source("page.add_init_script('x')")
    assert "forbidden_call: expose_function" in validate_routine_source("page.expose_function('f', g)")
    # in-page JS extraction must pass (it is the distiller's read mechanism):
    assert validate_routine_source("vals = page.eval_on_selector_all('.r', 'els => els.map(e => e.textContent)')") == []
    assert validate_routine_source("x = page.evaluate('1 + 1')") == []


def test_benign_page_routine_still_allowed() -> None:
    """The taught WebArena page surface (navigate + read + interact) must still pass the guard unchanged."""
    routine = (
        "page.goto(base_url + '/f/news')\n"
        "page.click('text=Submit')\n"
        "page.fill('#q', 'hello')\n"
        "page.press('#q', 'Enter')\n"
        "rows = page.query_selector_all('article')\n"
        "titles = [r.inner_text() for r in rows]\n"
        "finish(task_type='RETRIEVE', status='SUCCESS', retrieved_data=titles)\n"
    )
    assert validate_routine_source(routine) == []


def test_dunder_escape_rejected() -> None:
    """The classic ``__globals__`` / ``__class__`` sandbox escape is rejected."""
    assert any(v.startswith("dunder_attribute") for v in validate_routine_source("print((1).__class__.__bases__)"))
    assert any(v.startswith("dunder_attribute") for v in validate_routine_source("f = lambda: None\nprint(f.__globals__)"))


def test_dynamic_attribute_access_rejected() -> None:
    """getattr/setattr (dynamic attribute escapes) are rejected."""
    assert "forbidden_call: getattr" in validate_routine_source("getattr(apis, 'spotify')")
    assert "forbidden_call: setattr" in validate_routine_source("setattr(apis, 'x', 1)")


def test_forbidden_module_name_reference_rejected() -> None:
    """Referencing os/sys by name (even without import) is rejected defensively."""
    assert "forbidden_name: os" in validate_routine_source("x = os.environ\n")


def test_empty_and_syntax_error() -> None:
    """Empty source and unparseable source are rejected with clear reasons."""
    assert validate_routine_source("") == ["empty_routine"]
    assert validate_routine_source("   ") == ["empty_routine"]
    assert any(v.startswith("syntax_error") for v in validate_routine_source("def f(:\n  pass"))
