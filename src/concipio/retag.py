"""Rename tags in bulk, record what each became, and read older text
through that record [CPO§T36, CPO§T80]."""

import difflib
import re
import subprocess
import tempfile
import time
import tomllib
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from . import docs

RETIRED = ".cpo-retired.toml"
HEADER = """\
# Tags cpo retag renamed, and what each became. A retired tag is never
# defined again. Entries are read in order of time, so when two branches
# each add one, keep both.
"""


class RetagError(Exception):
    pass


def show(root, rev, path):
    """A file's bytes at a commit, or in the working tree for None, or
    None where it does not exist."""
    if rev is None:
        full = Path(root) / path
        return full.read_bytes() if full.is_file() else None
    out = subprocess.run(["git", "show", f"{rev}:{path}"], cwd=root, capture_output=True)
    return out.stdout if out.returncode == 0 else None


# Implements [CPO§T36]
def parse_batches(data):
    """The renames the retired list records, as (time, {old: new}), oldest
    first. Each entry is one `cpo retag`, applied all at once."""
    try:
        table = tomllib.loads(data.decode()).get("retag", {})
        out = sorted((str(at), dict(tags)) for at, tags in table.items())
    except (ValueError, TypeError, AttributeError) as e:
        raise RetagError(f"{RETIRED} cannot be read: {e}")
    for at, tags in out:
        names = [*tags, *tags.values()]
        if not all(isinstance(t, str) and docs.TAG.fullmatch(t) for t in names):
            raise RetagError(f"{RETIRED}: the entry of {at} holds something other than tags")
        if len(set(tags.values())) < len(tags):
            raise RetagError(f"{RETIRED}: the entry of {at} gives two tags one new name")
    return out


def batches(root, rev=None):
    data = show(root, rev, RETIRED)
    return parse_batches(data) if data else []


def renames_since(root, rev, until=None):
    """The renames recorded at `until`, or in the working tree, but not yet
    at `rev`: what happened to a text's tags since that commit."""
    now = batches(root, until)
    then = batches(root, rev) if now else []
    return [tags for at, tags in now if (at, tags) not in then]


# Implements [CPO§T36]
def retired(root):
    """Each retired tag and what it is called now. A tag that a swap or a
    chain gave to another statement is in use, not retired."""
    out = {}
    for _, tags in batches(root):
        out = {old: tags.get(new, new) for old, new in out.items()}
        out.update(tags)
        for new in tags.values():
            out.pop(new, None)
    return out


def render(entries):
    out = [HEADER]
    for at, tags in sorted(entries, key=lambda e: e[0]):
        out.append(f'\n[retag."{at}"]\n')
        out += [f'"{old}" = "{tags[old]}"\n' for old in sorted(tags, key=docs.sort_key)]
    return "".join(out)


def visible_lines(path, text):
    """The lines of a file as the citation finder reads them."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return [line for _, line in docs.prose_lines(text)] if docs.is_doc(path) \
        else text.splitlines()


def doc_prefix(root, path, text):
    """The one prefix a doc's own definitions use, which its short
    citations take [CPO§T7], or None."""
    if not docs.is_doc(path):
        return None
    found = {m["prefix"] for line in visible_lines(path, text)
             if (m := docs.DEFINITION.match(line))}
    found |= {s["prefix"] for s in docs.sources(root) if s["doc"] == path}
    return found.pop() if len(found) == 1 else None


# Implements [CPO§T80]
def rewrite(root, path, text, tags, defined):
    """A file's text with every definition and citation of the given tags
    renamed at once, and the places found, as (line, column, tag, form). Anything
    the citation finder does not count is left alone."""
    lines = text.splitlines(keepends=True)
    visible = visible_lines(path, text)
    prefix = doc_prefix(root, path, text)
    spots = [(i, s) for i, line in enumerate(visible)
             for s in docs.tag_sites(line, prefix, defined)
             if s.tag in tags and (s.form != "definition" or docs.is_doc(path))]
    # Short citations take the prefix the doc's definitions will have.
    own = [f"{m['prefix']}§{m['id']}" for line in visible if (m := docs.DEFINITION.match(line))]
    after = {tags.get(t, t).split("§")[0] for t in own}
    after = after.pop() if len(after) == 1 else prefix
    # From the end, so each place is still where it was found.
    for i, s in sorted(spots, key=lambda x: (x[0], -x[1].start)):
        if s.form == "pinned":
            continue
        new, line = tags[s.tag], lines[i]
        alone = line[s.start - 1:s.start] == "[" and line[s.end:s.end + 1] == "]"
        if s.form == "short" and (new.split("§")[0] == after or not alone):
            new = new.split("§", 1)[1]
        lines[i] = line[:s.start] + new + line[s.end:]
    return "".join(lines), [(i + 1, s.start, s.tag, s.form) for i, s in spots]


def defined_at(root, rev, tags):
    """Whether a tag was defined at a commit, or is in the working tree for
    None, for telling a list of plain numbers from a range."""
    def test(tag):
        if tag in tags:
            return True
        name = re.sub(r"([^\w§])", r"\\\1", tag)
        where = ["--untracked"] if rev is None else [rev]
        return subprocess.run(["git", "grep", "-qE", rf"\*\*{name}(:\*\*|\*\*:)", *where],
                              cwd=root, capture_output=True).returncode == 0
    return test


# Implements [CPO§T81]
def carry(root, path, data, renames, rev=None):
    """A doc's or code file's older bytes, as of `rev`, with the renames
    recorded since then applied in order."""
    if not renames:
        return data
    try:
        text = data.decode()
    except UnicodeDecodeError:
        return data
    for tags in renames:
        text, _ = rewrite(root, path, text, tags, defined_at(root, rev, tags))
    return text.encode()


# Implements [CPO§T81]
def earlier_texts(root, path, data):
    """The bytes with the recorded renames undone, newest first, one step
    at a time, for as long as redoing each gives back what it was undone
    from exactly. A step that may have written short citations in full is
    given both ways, with those citations full and all short."""
    try:
        text = data.decode()
    except UnicodeDecodeError:
        return
    for _, tags in reversed(batches(root)):
        back = {new: old for old, new in tags.items()}
        was, _ = rewrite(root, path, text, back, defined_at(root, None, {**tags, **back}))
        again, _ = rewrite(root, path, was, tags, defined_at(root, None, {**tags, **back}))
        if again != text:
            return
        if was != text:
            yield was.encode()
            short = shortened(root, path, was, tags)
            if short != was and rewrite(root, path, short, tags, defined_at(
                    root, None, {**tags, **back}))[0] == text:
                yield short.encode()
        text = was


def shortened(root, path, text, tags):
    """A doc's text with its full citations of the given tags, each alone in
    its brackets, made short where its own prefix is theirs."""
    prefix = doc_prefix(root, path, text)
    lines = text.splitlines(keepends=True)
    for i, line in enumerate(visible_lines(path, text) if prefix else ()):
        for s in sorted(docs.tag_sites(line), key=lambda s: -s.start):
            if s.form == "full" and s.tag in tags and s.tag.startswith(f"{prefix}§") \
                    and line[s.start - 1:s.start] == "[" and line[s.end:s.end + 1] == "]":
                at = s.start + len(prefix) + 1
                lines[i] = lines[i][:s.start] + lines[i][at:]
    return "".join(lines)


# Implements [CPO§T81]
def only_renames(root, sha, path):
    """Whether a commit changed a file only by the renames it recorded."""
    renames = renames_since(root, f"{sha}^", sha)
    old, new = show(root, f"{sha}^", path), show(root, sha, path)
    return bool(renames) and old is not None and \
        carry(root, path, old, renames, f"{sha}^") == new


# Implements [CPO§T81]
def line_times(root, path, lines, rev=None):
    """When each of a file's given lines was last changed, as author times,
    by git blame, looking past a commit where it changed a line only by the
    renames it recorded. An uncommitted change is None. Returns None if git
    cannot say."""
    if not lines:
        return []
    out = subprocess.run(["git", "-c", "core.quotepath=off", "blame", "--porcelain", "-L",
                          f"{min(lines)},{max(lines)}", *([rev] if rev else []), "--", path],
                         cwd=root, capture_output=True)
    if out.returncode != 0:
        return None
    commits, at = {}, None
    for l in out.stdout.decode(errors="replace").split("\n"):
        m = re.match(r"([0-9a-f]{40,}) (\d+) (\d+)", l)
        if m:
            at = commits.setdefault(m[1], {"lines": set(), "time": None, "previous": None})
            if int(m[3]) in lines:
                at["lines"].add(int(m[2]))
        elif l.startswith("author-time "):
            at["time"] = int(l.split()[1])
        elif l.startswith("previous "):
            at["previous"] = l.split(" ", 2)[1:]
    times = []
    for sha, c in commits.items():
        if not c["lines"]:
            continue
        here = None if set(sha) == {"0"} else sha
        kept = {}
        if c["previous"]:
            parent, was = c["previous"]
            renames = renames_since(root, parent, here)
            old, new = show(root, parent, was), show(root, here, path)
            if renames and old is not None and new is not None:
                a = carry(root, was, old, renames, parent).splitlines()
                b = new.splitlines()
                for i, j, n in difflib.SequenceMatcher(None, a, b, autojunk=False) \
                        .get_matching_blocks():
                    kept.update({j + k + 1: i + k + 1 for k in range(n)})
        if c["lines"] - set(kept):
            times.append(c["time"] if here else None)
        past = {kept[n] for n in c["lines"] if n in kept}
        if past:
            times += line_times(root, was, past, parent) or [c["time"] if here else None]
    return times


@dataclass
class Plan:
    """What a retag would do: each file's bytes before and after, by its
    absolute path, and the places it changes."""
    tags: dict
    names: dict
    where: dict
    files: dict = field(default_factory=dict)
    places: dict = field(default_factory=dict)
    left: list = field(default_factory=list)
    root: Path = None


# Implements [CPO§T80]
def read_map(path):
    """The pairs in a mapping file: `old new` on each line, with blank lines
    and `#` comments skipped."""
    pairs = []
    try:
        text = Path(path).read_text()
    except (OSError, UnicodeDecodeError) as e:
        raise RetagError(f"cannot read the mapping {path}: {e}")
    for n, line in enumerate(text.splitlines(), 1):
        words = re.sub(r"(^|\s)#.*", "", line).split()
        if words and len(words) != 2:
            raise RetagError(f"{path}:{n}: expected `old new`, not {line.strip()!r}")
        if words:
            pairs.append(tuple(words))
    if not pairs:
        raise RetagError(f"{path} names no tags")
    return pairs


# Implements [CPO§T5]
def once_defined(root, tag):
    """The latest commit in this history that shows the tag defined, before
    or after it, or None."""
    name = re.sub(r"([.\[\]*^$\\+?(){}|])", r"\\\1", tag)
    out = subprocess.run(
        ["git", "-c", "core.quotepath=off", "log", "--format=%h", "--name-only", "--no-renames",
         "-G", rf"\*\*{name}(:\*\*|\*\*:)", "--", *(f"*{e}" for e in docs.DOC_EXTENSIONS)],
        cwd=root, capture_output=True, text=True)
    sha = None
    for line in filter(None, out.stdout.splitlines()):
        if re.fullmatch(r"[0-9a-f]{7,40}", line):
            sha = line
            continue
        for rev in (sha, f"{sha}^"):
            # An example in a code block defines nothing.
            text = (show(root, rev, line) or b"").decode(errors="replace")
            if any((m := docs.DEFINITION.match(l)) and f"{m['prefix']}§{m['id']}" == tag
                   for l in visible_lines(line, text)):
                return sha
    return None


# Implements [CPO§T82]
def check_pairs(root, pairs, defs, errors):
    """The mapping, in full tags, or a RetagError listing everything wrong
    with it."""
    gone = retired(root)
    wrong, tags = [], {}
    for asked, new in pairs:
        found = docs.resolve(asked, defs)
        if len(found) > 1:
            wrong.append(f"{asked} is ambiguous: {', '.join(sorted(found))}")
            continue
        if not found:
            past = [t for t in gone if asked in (t, t.split("§", 1)[1])]
            wrong.append(f"{asked} is not defined" + (
                f": it already became {gone[past[0]]}" if past else ""))
            continue
        old, new = found[0], docs.typed(new)
        if "§" not in new:
            new = f"{old.split('§')[0]}§{new}"
        if not docs.TAG.fullmatch(new):
            wrong.append(f"{new} is not a tag: an ID is a number, after "
                         "capital letters if any, as M3, or a name and a dot, as Exp.Store.3")
        elif new == old:
            wrong.append(f"{old} is renamed to itself")
        elif old in tags:
            wrong.append(f"{old} is renamed twice, to {tags[old]} and {new}")
        elif new in tags.values():
            wrong.append(f"{new} would name two statements")
        elif defs[old].heading:
            wrong.append(f"{old} is a numbered heading; renumber the heading by hand")
        elif any(e.startswith(f"{old} is defined twice") for e in errors):
            wrong.append(next(e for e in errors if e.startswith(f"{old} is defined twice")))
        tags.setdefault(old, new)
    for old, new in tags.items():
        if new in tags:
            continue
        if new in defs:
            wrong.append(f"{new} is already defined, at {defs[new].path}:{defs[new].line}")
        elif new in gone:
            wrong.append(f"{new} is retired: it became {gone[new]}, and IDs are never reused")
        elif sha := once_defined(root, new):
            wrong.append(f"{new} is retired: it was defined in commit {sha}, and IDs are never "
                         "reused")
    if wrong:
        raise RetagError("nothing can be renamed:\n  " + "\n  ".join(wrong))
    return tags


# Implements [CPO§T80]
def plan(root, pairs, skip=None):
    """Work out a retag without writing anything, or reading the mapping file
    itself, `skip`, as a file that cites: check the mapping, rewrite
    every file in memory, and read the result back to check that each
    citation still cites the statement it did."""
    from .cli import baseline_path
    root = Path(root)
    files = [f for f in docs.tracked_files(root) if (root / f).resolve() != skip]
    _, defs, errors = docs.load(root=root, files=files)
    tags = check_pairs(root, pairs, defs, errors)
    p = Plan(tags, {t: defs[t].name for t in tags},
             {t: (defs[t].path, defs[t].line) for t in tags}, root=root)
    old_archive = docs.archived(root, files)
    ids = [t.split("§", 1)[1] for t in tags]
    pinned = set()
    for f in files:
        if f in old_archive:
            continue
        data = (root / f).read_bytes()
        try:
            text = data.decode()
        except UnicodeDecodeError:
            if any(defs[t].path == f for t in tags):
                raise RetagError(f"{f} is not UTF-8, so its tags cannot be rewritten")
            continue
        if not any(i in text for i in ids):
            continue
        new, places = rewrite(root, f, text, tags, defs.__contains__)
        pinned |= {(f, n, col) for n, col, _, form in places if form == "pinned"}
        places = [(n, tag, form) for n, _, tag, form in places if form != "pinned"]
        if new != text:
            p.files[root / f] = (data, new.encode())
            p.places[f] = places
    # Settings and the baseline name tags too, as a schema's `under` does.
    for path in (docs.config_path(root), baseline_path(root)):
        if path is not None and path.exists():
            data = path.read_bytes()
            new = docs.TAG.sub(lambda m: tags.get(m.group(0), m.group(0)), data.decode())
            if new.encode() != data:
                p.files[path] = (data, new.encode())
                label = str(path.relative_to(root)) if path.is_relative_to(root) else str(path)
                p.places[label] = [
                    (n, m.group(0), "setting")
                    for n, l in enumerate(data.decode().splitlines(), 1)
                    for m in docs.TAG.finditer(l) if m.group(0) in tags]
    read_back(p, files, defs, pinned)
    p.left = left_alone(p, defs, skip)
    known = batches(root)
    at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    if known and at <= known[-1][0]:
        at = later(known[-1][0])
    listed = root / RETIRED
    p.files[listed] = (listed.read_bytes() if listed.exists() else None,
                       render(known + [(at, tags)]).encode())
    return p


def later(stamp):
    """A time just after an entry's, so a new entry always sorts last."""
    import calendar
    try:
        t = calendar.timegm(time.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ"))
    except ValueError:
        raise RetagError(f"{RETIRED}: {stamp!r} is not a time such as 2026-01-02T03:04:05Z")
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t + 1))


# Implements [CPO§T82]
def read_back(p, files, defs, pinned):
    """Load the rewritten tree beside the real one and compare what each
    place cites, so a rename that would lose or gain a citation is refused."""
    with tempfile.TemporaryDirectory(prefix="cpo-retag-") as tmp:
        tmp = Path(tmp)
        for f in files:
            (tmp / f).parent.mkdir(parents=True, exist_ok=True)
            if p.root / f in p.files:
                (tmp / f).write_bytes(p.files[p.root / f][1])
            else:
                (tmp / f).symlink_to((p.root / f).resolve())
        cfg = docs.config_path(p.root)
        if cfg is not None:
            (tmp / ".cpo").write_bytes(p.files[cfg][1] if cfg in p.files else cfg.read_bytes())
        _, after, _ = docs.load(root=tmp, files=files)

        # A tag pinned to a release names what that release called it.
        still = {(f, n, s.start) for f in {f for f, _, _ in pinned}
                 for n, line in enumerate(visible_lines(f, (tmp / f).read_text()), 1)
                 for s in docs.tag_sites(line) if s.form == "pinned" and s.tag in p.tags}

    # A role counts only in code; in a doc, a short citation has none and a
    # full one may.
    def places(defs, pins, tags):
        return Counter((c.path, c.line, "" if docs.is_doc(c.path) else c.role, tags.get(t, t))
                       for t, d in defs.items() for c in d.citations
                       if (c.path, c.line, c.col) not in pins)
    before, now = places(defs, pinned, p.tags), places(after, still, {})
    wrong = [f"{t} would no longer be defined at {d.path}:{d.line}" for t, d in defs.items()
             if (e := after.get(p.tags.get(t, t))) is None or (e.path, e.line) != (d.path, d.line)]
    wrong += [f"{path}:{line} would no longer cite {tag}; write that citation in full, in "
              "brackets of its own, first" for path, line, _, tag in sorted((before - now))]
    wrong += [f"{path}:{line} already cites {tag}, which nothing defines yet, so it would come "
              "to cite this statement; settle that citation first"
              for path, line, _, tag in sorted((now - before))]
    if wrong:
        raise RetagError("nothing can be renamed:\n  " + "\n  ".join(wrong))


# Implements [CPO§T83]
def left_alone(p, defs, skip):
    """Where text still names a tag being retired in a form that is no
    citation: an example, a range, a list broken over two lines, or a file
    Concipio does not read. As (path, line, text)."""
    gone = [t for t in p.tags if t not in p.tags.values()]
    if not gone:
        return []
    full = re.compile("|".join(rf"{re.escape(t)}(?![\w])" for t in gone))
    out = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                         cwd=p.root, capture_output=True, text=True, check=True).stdout
    prefixes = {}
    for d in defs.values():
        prefixes.setdefault(d.path, set()).add(d.tag.split("§")[0])
    found = []
    for f in sorted(filter(None, out.split("\0"))):
        path = p.root / f
        if not path.is_file() or path.name in docs.OWN_FILES or path.resolve() == skip:
            continue
        data = p.files[path][1] if path in p.files else path.read_bytes()
        try:
            lines = data.decode().splitlines()
        except UnicodeDecodeError:
            continue
        for n, line in enumerate(lines, 1):
            # A bare ID is taken for a mention only where its prefix is
            # plain, in a doc of the family or beside a full tag.
            near = prefixes.get(f, set()) | {m[1] for m in docs.TAG.finditer(line)}
            if full.search(line) or any(
                    re.search(rf"(?<![\w§.-]){re.escape(i)}(?![\w-])", line)
                    for prefix, i in (t.split("§", 1) for t in gone)
                    if prefix in near and i[0].isalpha()):
                found.append((f, n, line.strip()))
    return found


# Implements [CPO§T82]
def apply(p):
    """Write a plan's files, all or none, refusing if any changed since it
    was made."""
    for path, (old, _) in p.files.items():
        if (path.read_bytes() if path.exists() else None) != old:
            raise RetagError(f"{path} changed while the retag was worked out; nothing was written")
    done = []
    try:
        for path, (old, new) in p.files.items():
            done.append((path, old))
            path.write_bytes(new)
    except OSError as e:
        for path, old in done:
            if old is None:
                path.unlink(missing_ok=True)
            else:
                path.write_bytes(old)
        raise RetagError(f"could not write {path}: {e}; every file is as it was")
