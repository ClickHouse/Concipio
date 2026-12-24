import datetime
import os
import subprocess

import pytest

from concipio import cli, doc_model, docs, lint, retag, signing

TOP = """# Top

See [a](a.md) and [b](b.md).

- **X§M1:** The master's own.
"""
A = """# A

{Signed="Josh 2026-11-16T21:03:07Z"}

- **X§B1:** First.
- **X§B2:** Second, after [B1] and [B1, B3], like X§M1.
  - **X§B3:** Nested.

An example, `[B2]` and `X§B2`:

```c
/* Implements [X§B2] */
```
"""
B = "# B\n\n**X§O1:** Own; see X§B2 and [O1].\n"


def git(repo, *args, when=None):
    env = dict(os.environ, **({"GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when} if when else {}))
    subprocess.run(["git", "-c", "user.email=t@e", "-c", "user.name=T", *args], cwd=repo,
                   check=True, capture_output=True, env=env)


def commit(repo, message="change", when=None):
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", message, when=when)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    repo = tmp_path / "repo"
    repo.mkdir()
    for name, text in {"README.md": TOP, "a.md": A, "b.md": B,
                       "x.py": "# Implements [X§B2]\ndef f():\n    return 1\n"}.items():
        (repo / name).write_text(text)
    git(repo, "init", "-q")
    commit(repo)
    return repo


def run(repo, *pairs):
    retag.apply(retag.plan(repo, list(pairs)))


def refused(repo, *pairs):
    before = {f: (repo / f).read_bytes() for f in docs.tracked_files(repo)}
    with pytest.raises(retag.RetagError) as e:
        run(repo, *pairs)
    assert {f: (repo / f).read_bytes() for f in docs.tracked_files(repo)} == before
    assert not (repo / retag.RETIRED).exists() or b"X" in (repo / retag.RETIRED).read_bytes()
    return str(e.value)


def problems(repo):
    files = docs.tracked_files(repo)
    _, defs, errors = docs.load(root=repo, files=files)
    assert errors == []
    limits = {"statement_limit": 20, "section_limit": 60, "breadth_limit": 200,
              "master": "README.md", "postponed": []}
    return [(p.path, p.rule, p.key, p.message)
            for p in lint.check(repo, files, defs, limits, docs.config(repo))[0]]


# Tests [CPO§T80]
def test_a_rename_reaches_every_citation_and_leaves_examples(repo):
    (repo / "y.rs").write_text("/// Tests [X§B2], not X§B21 or X§B2@v1.\nfn f() {}\n")
    (repo / "z.sql").write_bytes(b"-- See X\xc2\xa7B2.\r\nselect 1;\r\n")
    run(repo, ("X§B2", "X§O9"))
    a = (repo / "a.md").read_text()
    assert "- **X§O9:** Second, after [B1] and [B1, B3], like X§M1." in a
    assert "`[B2]` and `X§B2`" in a and "/* Implements [X§B2] */" in a
    assert (repo / "b.md").read_text() == B.replace("X§B2", "X§O9")
    assert (repo / "x.py").read_text().startswith("# Implements [X§O9]\n")
    assert (repo / "y.rs").read_text().startswith("/// Tests [X§O9], not X§B21 or X§B2@v1.\n")
    assert (repo / "z.sql").read_bytes() == b"-- See X\xc2\xa7O9.\r\nselect 1;\r\n"


# Tests [CPO§T80]
def test_a_short_name_and_short_citations(repo):
    run(repo, ("B1", "O9"), ("B3", "B7"))
    assert "[O9] and [O9, B7]" in (repo / "a.md").read_text()


# Tests [CPO§T80]
def test_swaps_and_chains_apply_at_once(repo):
    run(repo, ("X§B1", "X§B2"), ("X§B2", "X§B1"), ("X§B3", "X§B4"), ("X§O1", "X§O2"))
    a = (repo / "a.md").read_text()
    assert "**X§B2:** First." in a and "**X§B1:** Second, after [B2] and [B2, B4]" in a
    assert retag.retired(repo) == {"X§B3": "X§B4", "X§O1": "X§O2"}, "a swapped tag is in use"
    run(repo, ("X§B4", "X§B5"), ("X§B1", "X§B6"))
    assert retag.retired(repo) == {"X§B3": "X§B5", "X§B4": "X§B5", "X§O1": "X§O2",
                                   "X§B1": "X§B6"}
    commit(repo)
    assert not [p for p in problems(repo) if p[1] in ("dangling-tag", "stale-signature")]


# Tests [CPO§T80]
def test_a_text_moved_by_hand_before_or_after(repo):
    line = "- **X§B1:** First.\n"
    (repo / "a.md").write_text(A.replace(line, ""))
    (repo / "b.md").write_text(B + "\n" + line)
    run(repo, ("X§B1", "X§O2"))
    assert "- **X§O2:** First." in (repo / "b.md").read_text()
    moved = "  - **X§B3:** Nested.\n"
    run(repo, ("X§B3", "X§O3"))
    a = (repo / "a.md").read_text().replace(moved.replace("B3", "O3"), "")
    (repo / "a.md").write_text(a)
    (repo / "b.md").write_text((repo / "b.md").read_text() + "- **X§O3:** Nested.\n")
    assert not [p for p in problems(repo) if p[1] in ("dangling-tag", "split-namespace")]


# Tests [CPO§T80]
def test_a_whole_prefix_may_change(repo):
    run(repo, *((f"X§{i}", f"NEW§{i}") for i in ("M1", "B1", "B2", "B3", "O1")))
    assert "- **NEW§B2:** Second, after [B1] and [B1, B3], like NEW§M1." in \
        (repo / "a.md").read_text()
    (repo / "x.py").write_text("# Implements [X§B2]\ndef f():\n    return 1\n")
    [p] = [p for p in problems(repo) if p[1] == "dangling-tag"]
    assert "it became NEW§B2 (Second" in p[3], "though nothing now uses the old prefix"


# Tests [CPO§T80]
def test_settings_and_the_baseline_follow(repo):
    (repo / ".cpo").write_text('[[schema]]\nunder = "X§B2"\nrequire = ["Owner"]\n')
    (repo / ".cpo-baseline.toml").write_text(
        '[[problem]]\nrule = "schema"\npath = "a.md"\nkey = "X§B2:fields"\nvalue = 1\n')
    run(repo, ("X§B2", "X§B9"))
    assert 'under = "X§B9"' in (repo / ".cpo").read_text()
    assert 'key = "X§B9:fields"' in (repo / ".cpo-baseline.toml").read_text()


# Tests [CPO§T82]
def test_a_bad_mapping_writes_nothing_and_says_all_that_is_wrong(repo):
    said = refused(repo, ("X§B8", "X§B9"), ("X§B1", "X§O1"), ("X§B2", "X§B2"), ("X§B3", "X§b"))
    for part in ("X§B8 is not defined", "X§O1 is already defined, at b.md:3",
                 "X§B2 is renamed to itself", "X§b is not a tag"):
        assert part in said
    assert "renamed twice" in refused(repo, ("X§B1", "X§B8"), ("B1", "X§B9"))
    assert "two statements" in refused(repo, ("X§B1", "X§B9"), ("X§B2", "X§B9"))
    (repo / "b.md").write_text(B + "\n**X§B1:** Copied.\n")
    assert "defined twice" in refused(repo, ("X§B1", "X§B9"))


# Tests [CPO§T82], and Tests [CPO§T5]
def test_a_retired_tag_is_never_reused(repo):
    (repo / "b.md").write_text(B + "\n**X§O2:** Short-lived.\n\n    **X§O3:** An example.\n")
    commit(repo)
    (repo / "b.md").write_text(B)
    commit(repo)
    assert "X§O2 is retired: it was defined in commit" in refused(repo, ("X§B1", "X§O2"))
    run(repo, ("X§B1", "X§O3"))
    assert "X§B1 is retired: it became X§O3" in refused(repo, ("X§B2", "X§B1"))
    assert "it already became X§O3" in refused(repo, ("B1", "X§O9"))


# Tests [CPO§T82]
def test_a_numbered_heading_is_not_renamed(repo):
    (repo / "D.md").write_text("# D\n\n## 1. One\n\nText.\n")
    (repo / ".cpo").write_text('[[source]]\ndoc = "D.md"\n')
    assert "numbered heading" in refused(repo, ("D§1", "D§2"))


# Tests [CPO§T82]
def test_a_rename_that_would_change_what_is_cited_is_refused(repo):
    (repo / "x.py").write_text("# See X§O9.\n")
    assert "x.py:1 already cites X§O9" in refused(repo, ("X§B2", "X§O9"))
    (repo / "x.py").write_text("\n")
    # a.md would define tags under two prefixes, so its [B1, B3] names neither.
    assert "a.md:6 would no longer cite X§B1" in refused(repo, ("X§B2", "Y§B2"))
    alone = refused(repo, ("X§O1", "X§B1"))
    assert "already defined" in alone


# Tests [CPO§T82]
def test_a_role_word_in_a_doc_or_a_pinned_tag_stops_no_rename(repo):
    (repo / "a.md").write_text(A.replace("First.", "First. Implements [O1]."))
    (repo / "x.py").write_text("# See X§B1@v1, X§M1@v1, and Implements [X§B2]\ndef f():\n    return 1\n")
    commit(repo)
    run(repo, ("X§O1", "Y§O1"))
    assert "Implements [Y§O1]" in (repo / "a.md").read_text()
    run(repo, ("X§B1", "X§B2"), ("X§B2", "X§B1"))
    assert (repo / "x.py").read_text().startswith("# See X§B1@v1, X§M1@v1, and Implements [X§B1]\n")


# Tests [CPO§T80]
def test_a_list_of_plain_numbers_is_renamed_only_where_it_cites(repo):
    (repo / "b.md").write_text("# B\n\n**Y§1:** One, [1, 2], in [1, 64].\n\n**Y§2:** Two.\n")
    commit(repo)
    run(repo, ("Y§1", "Y§7"))
    assert "**Y§7:** One, [7, 2], in [1, 64]." in (repo / "b.md").read_text()


# Tests [CPO§T80]
def test_the_command_previews_until_told_to_write(repo, monkeypatch, capsys):
    monkeypatch.chdir(repo)
    (repo / "x.py").write_text("# The range [X§B1–B2]\n# Implements [X§B2]\ndef f():\n    pass\n")
    (repo / "map.txt").write_text("# comment\nX§B2 X§O9  # why\n\nB1 O8\n")
    assert cli.main(["retag", "--human", "--map", "map.txt"]) == 0
    out = capsys.readouterr().out
    assert "X§B2 -> X§O9 (Second, after [B1] and [B1, B3], like X§M1.), at a.md:6, cited 2" in out
    assert "Nothing was written" in out and "map.txt" not in out
    assert (repo / "a.md").read_text() == A and not (repo / retag.RETIRED).exists()
    assert cli.main(["retag", "--human", "--map", "map.txt", "--write"]) == 0
    assert "**X§O9:**" in (repo / "a.md").read_text()
    assert cli.main(["retag", "B1", "B9"]) == 1
    assert "it already became X§O8" in capsys.readouterr().err
    cli.main(["show", "B2"])
    assert "X§B2 became X§O9 (Second" in capsys.readouterr().err
    (repo / "map.txt").write_text("X§B3\n")
    assert cli.main(["retag", "--map", "map.txt"]) == 1
    assert "map.txt:1: expected `old new`" in capsys.readouterr().err


# Tests [CPO§T83]
def test_mentions_that_are_no_citation_are_listed(repo):
    (repo / "x.py").write_text("# The range [X§B1–B2]\nB2 = 1\n# As X§B2@v1 had it\n")
    (repo / "CLAUDE.md").write_text("Keep X§B2, not X§B21.\n")
    p = retag.plan(repo, [("X§B2", "X§O9")])
    assert [(f, n) for f, n, _ in p.left] == [
        ("CLAUDE.md", 1), ("a.md", 9), ("a.md", 12), ("x.py", 1), ("x.py", 3)]


# Tests [CPO§T36]
def test_lint_says_what_a_retired_tag_became_and_refuses_its_reuse(repo):
    run(repo, ("X§B2", "X§O9"))
    run(repo, ("X§O9", "X§O10"))
    (repo / "x.py").write_text("# Implements [X§B2]\ndef f():\n    return 1\n")
    (repo / "README.md").write_text(TOP + "- **X§O9:** Again.\n")
    got = {(rule, key): message for _, rule, key, message in problems(repo)}
    assert "retired: it became X§O10 (Second" in got["dangling-tag", "X§B2"]
    assert "retired: it became X§O10" in got["reused-tag", "X§O9"]


# Tests [CPO§T36]
def test_entries_from_two_branches_merge_by_keeping_both(repo):
    one = [("2026-01-02T00:00:00Z", {"X§B1": "X§B8"})]
    two = [("2026-01-01T00:00:00Z", {"X§B2": "X§B1"})]
    text = retag.render(one) + retag.render(two).replace(retag.HEADER, "")
    assert retag.parse_batches(text.encode()) == two + one
    with pytest.raises(retag.RetagError):
        retag.parse_batches(b"<<<<<<< HEAD\n")
    with pytest.raises(retag.RetagError):
        retag.parse_batches('[retag."1"]\n"X§1" = "X§3"\n"X§2" = "X§3"\n'.encode())


def standing(repo, require=None, path="a.md"):
    doc = doc_model.parse((repo / path).read_bytes())
    return signing.standing(repo, path, doc, signing.targets(path, doc)[0], require)


# Tests [CPO§W59]
def test_a_signature_survives_a_retag_and_nothing_more(repo):
    run(repo, ("X§B1", "X§O9"), ("X§B2", "X§B1"))
    assert standing(repo) == "signed", "before the retag is committed"
    commit(repo)
    assert standing(repo) == "signed"
    run(repo, ("X§O9", "X§B5"))
    commit(repo)
    assert standing(repo) == "signed", "through two retags"
    path = repo / "a.md"
    text = path.read_text()
    for was, now in (("First.", "Firstly."), ("[B5, B3]", "[B1, B3]"), ("`X§B2`", "`X§B1`"),
                     ("[B5] and", "[B2] and")):
        assert was in text
        path.write_text(text.replace(was, now))
        assert standing(repo) == "stale", f"{was} edited to {now}"


# Tests [CPO§W59]
def test_an_edit_committed_with_a_retag_makes_the_signature_stale(repo):
    run(repo, ("X§B1", "X§O9"))
    path = repo / "a.md"
    path.write_text(path.read_text().replace("First.", "Firstly."))
    commit(repo)
    assert standing(repo) == "stale"
    doc = doc_model.parse(path.read_bytes())
    then = signing.before(repo, "a.md", doc, signing.targets("a.md", doc)[0], display=True)
    assert b"**X\xc2\xa7O9:** First." in then, "the diff a person sees shows only the edit"


# Tests [CPO§W59]
def test_a_rename_by_hand_makes_the_signature_stale(repo):
    path = repo / "a.md"
    path.write_text(A.replace("B1", "O9"))
    commit(repo)
    assert standing(repo) == "stale"


# Tests [CPO§W59]
def test_a_section_whose_title_cites_a_renamed_tag_keeps_its_signature(repo):
    (repo / "b.md").write_text(
        '# B\n\n**X§O1:** Own.\n\n## On X§B2\n\n{Signed="Josh 2026-11-16T21:03:07Z"}\n\nText.\n')
    commit(repo)
    run(repo, ("X§B2", "X§B9"))
    commit(repo)
    assert signing.lint_problems(repo, ["b.md"]) == []


@pytest.fixture
def key(repo, tmp_path):
    key = tmp_path / "key"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "", "-f", str(key)],
                   check=True)
    public = (tmp_path / "key.pub").read_text().split()
    (repo / ".cpo-signers").write_text(f"Josh {public[0]} {public[1]}\n")
    doc = doc_model.parse((repo / "a.md").read_bytes())
    signing.sign(repo, "a.md", signing.targets("a.md", doc)[0], "Josh", str(key))
    assert standing(repo) == "proven"
    return str(key)


# Tests [CPO§W59]
@pytest.mark.parametrize("committed", [True, False])
def test_a_sig_is_retagged_not_proven(repo, key, committed):
    if committed:
        commit(repo)
    run(repo, ("X§B1", "X§B2"), ("X§B2", "X§B1"))
    run(repo, ("X§B3", "X§O9"))
    assert standing(repo) == "retagged"
    commit(repo, "the signature and the retag, squashed" if not committed else "retag")
    assert standing(repo) == "retagged" and signing.lint_problems(repo, ["a.md"]) == []
    assert standing(repo, "ssh") == "outdated"
    (repo / ".cpo").write_text('[signing]\nrequire = "ssh"\n')
    [p] = signing.lint_problems(repo, ["a.md"])
    assert p.rule == "unproven-signature" and "before cpo retag" in p.message
    text = (repo / "a.md").read_text()
    (repo / "a.md").write_text(text.replace("First.", "Firstly."))
    assert standing(repo) == "stale"
    # A forged Sig is not saved by a retag.
    sig = text.split('Sig="')[1].split('"')[0]
    (repo / "a.md").write_text(text.replace(sig, sig[:-8] + "AAAAAAA="))
    assert standing(repo) == "invalid"


# Tests [CPO§W59]
def test_a_sig_squashed_with_a_retag_survives_a_citation_written_in_full(repo, key):
    (repo / "a.md").write_text(A.replace("First.", "First, by [O1]."))
    doc = doc_model.parse((repo / "a.md").read_bytes())
    signing.sign(repo, "a.md", signing.targets("a.md", doc)[0], "Josh", key)
    run(repo, ("X§O1", "Y§O1"))
    commit(repo, "the signature and the retag, squashed")
    assert "by [Y§O1]" in (repo / "a.md").read_text()
    assert standing(repo) == "retagged"
    (repo / "a.md").write_text((repo / "a.md").read_text().replace("First, by", "First, not by"))
    assert standing(repo) == "stale"


# Tests [CPO§W59]
def test_a_sig_survives_a_citation_that_had_to_be_written_in_full(repo, key):
    (repo / "a.md").write_text(A.replace("First.", "First, by [O1]."))
    doc = doc_model.parse((repo / "a.md").read_bytes())
    signing.sign(repo, "a.md", signing.targets("a.md", doc)[0], "Josh", key)
    commit(repo)
    run(repo, ("X§O1", "Y§O1"))
    commit(repo)
    assert "by [Y§O1]" in (repo / "a.md").read_text()
    assert standing(repo) == "retagged", "by the commit that wrote it"
    (repo / "a.md").write_text((repo / "a.md").read_text().replace("First,", "Firstly,"))
    assert standing(repo) == "stale"


UPDATED = "- **X§B1:** First, by [O1]. {Updated=2026-01-05}\n  It runs on, citing X§B2.\n"


def updated(repo):
    (repo / "a.md").write_text(A.replace("- **X§B1:** First.\n", UPDATED))
    commit(repo, when="2026-01-05T12:00:00")


def stale(repo):
    return [k for _, rule, k, _ in problems(repo) if rule in ("stale-updated", "unverified-critical")]


# Tests [CPO§T81]
def test_updated_survives_a_retag_and_not_an_edit_beside_it(repo):
    updated(repo)
    assert stale(repo) == []
    run(repo, ("X§B1", "X§O9"), ("X§B2", "X§O8"))
    assert stale(repo) == [], "before the retag is committed"
    commit(repo, when="2026-02-01T12:00:00")
    run(repo, ("X§O8", "X§O7"))
    commit(repo, when="2026-03-01T12:00:00")
    assert stale(repo) == []
    path = repo / "a.md"
    text = path.read_text()
    run(repo, ("X§O7", "X§O6"))
    path.write_text(path.read_text().replace("It runs on", "It runs on and on"))
    assert stale(repo) == ["X§O9"]
    commit(repo, when="2026-04-01T12:00:00")
    assert stale(repo) == ["X§O9"]
    assert "2026-04-01" in next(m for _, r, _, m in problems(repo) if r == "stale-updated")
    assert "It runs on," in text


# Tests [CPO§T81]
def test_verified_survives_a_retag_of_the_code_and_not_an_edit_beside_it(repo):
    day = (datetime.date.today() - datetime.timedelta(days=3)).isoformat()
    (repo / "README.md").write_text(TOP + f"- **X§M2:** Vital. {{Importance=critical Verified={day}}}\n")
    code = repo / "x.py"
    code.write_text("# Implements [X§M2]\ndef f():\n    return 1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--amend", "-m", "a", when=f"{day}T01:00:00")
    assert stale(repo) == []
    run(repo, ("X§M2", "X§M3"))
    commit(repo)
    assert stale(repo) == []
    run(repo, ("X§M3", "X§M4"))
    code.write_text(code.read_text().replace("return 1", "return 2"))
    commit(repo)
    assert stale(repo) == ["X§M4"]


# Tests [CPO§T80]
def test_a_file_changed_meanwhile_stops_the_write(repo):
    p = retag.plan(repo, [("X§B1", "X§B9")])
    (repo / "b.md").write_text(B.replace("Own", "Mine"))
    retag.apply(p)
    assert "Mine" in (repo / "b.md").read_text(), "b.md was not the retag's to write"
    p = retag.plan(repo, [("X§B2", "X§B8")])
    (repo / "b.md").write_text(B)
    a = (repo / "a.md").read_bytes()
    with pytest.raises(retag.RetagError):
        retag.apply(p)
    assert (repo / "a.md").read_bytes() == a


# Tests [CPO§T80]
def test_a_citation_after_a_definition_is_found_where_it_is(repo):
    _, defs, _ = docs.load(root=repo)
    [c] = [c for c in defs["X§M1"].citations if c.path == "a.md"]
    assert A.splitlines()[c.line - 1][c.col:c.end] == "X§M1"


# Tests [CPO§T84]
def test_tags_may_be_named_with_dotted_namespaces(repo):
    run(repo, ("B1", "Exp.Store.1"), ("X§B2", "X#Exp.Store.2"), ("B3", "Exp.Store.10"), ("O1", "Exp.1"))
    a = (repo / "a.md").read_text()
    assert "- **X§Exp.Store.2:** Second, after [Exp.Store.1] and [Exp.Store.1, Exp.Store.10], like X§M1." in a
    assert (repo / "x.py").read_text().startswith("# Implements [X§Exp.Store.2]\n")
    _, defs, errors = docs.load(repo)
    assert not errors and not defs.unresolved
    assert defs["X§Exp.Store.10"].parent == "X§Exp.Store.2"
    assert [c.role for c in defs["X§Exp.Store.2"].citations if c.path == "x.py"] == ["implementation"]
    assert sorted(defs, key=docs.sort_key) == [
        "X§Exp.1", "X§Exp.Store.1", "X§Exp.Store.2", "X§Exp.Store.10", "X§M1"]
    # Exp and Exp.Store are namespaces apart, so neither doc splits one.
    assert not lint.split_namespaces(defs)


# Tests [CPO§T86]
@pytest.mark.parametrize("asked, listed", [
    ("Exp", ["X§Exp.1"]), ("X#Exp", ["X§Exp.1"]), ("Exp.Store", ["X§Exp.Store.3"]),
    ("Exp.", ["X§Exp.1", "X§Exp.Store.3"]), ("X§Exp.", ["X§Exp.1", "X§Exp.Store.3"]),
    ("M", ["X§M1", "X§M12", "Y§M1"]), ("M1", ["X§M1", "Y§M1"]), ("MA", ["X§MA1"]), ("Y", ["Y§M1"]), ("Y§M", ["Y§M1"]),
    ("X§", ["X§Exp.1", "X§Exp.Store.3", "X§M1", "X§M12", "X§MA1"])])
def test_list_limits_to_a_namespace(asked, listed):
    tags = ["X§Exp.1", "X§Exp.Store.3", "X§M1", "X§M12", "X§MA1", "Y§M1"]
    assert [t for t in tags if docs.within(t, docs.typed(asked))] == listed


# Tests [CPO§T84]
def test_a_bracketed_name_cites_only_a_namespace_some_doc_defines(tmp_path):
    git(tmp_path, "init", "-q")
    (tmp_path / "a.md").write_text(
        "- **X§Exp.Store.1:** One, as in [Fig.2] and [Exp.9].\n- **X§Exp.Store.2:** Two, after [Exp.Store.7].\n")
    _, defs, _ = docs.load(tmp_path)
    assert [u[2] for u in defs.unresolved] == ["X§Exp.Store.7"]


# Tests [CPO§T84]
@pytest.mark.parametrize("ident, parts", [
    ("3", ("", 3)), ("M3", ("M", 3)), ("STORE12", ("STORE", 12)), ("M50.k3", ("M", 50)),
    ("Store.3", ("Store", 3)), ("Exp.Store.3", ("Exp.Store", 3)), ("T.4.k3", ("T", 4))])
def test_an_id_has_a_namespace_and_a_number(ident, parts):
    assert docs.TAG.fullmatch(f"X§{ident}")
    assert docs.namespace(ident) == parts


# Tests [CPO§T84]
@pytest.mark.parametrize("ident", ["Exp.Store", "exp.1", "Exp.Store3", "Exp..1", "S3.Store.1"])
def test_other_names_are_not_ids(ident):
    assert not docs.TAG.fullmatch(f"X§{ident}")


# Tests [CPO§T85]
def test_a_hash_stands_for_the_section_sign_when_typed(repo, monkeypatch, capsys):
    monkeypatch.chdir(repo)
    assert cli.main(["show", "X#B2"]) == 0
    assert "X§B2" in capsys.readouterr().out
    assert cli.main(["list", "X#B"]) == 0
    assert "X§B1" in capsys.readouterr().out
    # In a file it is not a tag: `X#1` may be an issue.
    (repo / "b.md").write_text(B + "\nSee X#B9 and X#1.\n")
    assert not docs.load(repo)[1].unresolved
