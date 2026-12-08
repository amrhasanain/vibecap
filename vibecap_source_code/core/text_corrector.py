import json
import re
import difflib
from rich.console import Console

console = Console()
MODEL = "openai/gpt-oss-120b"
CHUNK = 250          # كلمات بتتعدّل في كل طلب
CONTEXT = 40         # كلمات قبل/بعد للقراءة فقط
RETRIES = 2
MIN_SIMILARITY = 0.75
MAX_SUMMARY_CHARS = 15000

ARABIC = re.compile(r"[\u0600-\u06FF]")
LATIN = re.compile(r"[A-Za-z]")

# ---------- 1) ملخص الفيديو + قاموس المصطلحات ----------
SUMMARY_SYSTEM = (
    "You read a full video transcript (auto-generated, may contain recognition errors). "
    "Return the video's topic in one sentence and a glossary of proper nouns, brand names, "
    "and technical terms that appear in it, written in their correct spelling "
    "(Latin letters for foreign terms). Only include terms you are confident about."
)
SUMMARY_SCHEMA = {
    "name": "video_summary",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {
            "topic": {"type": "string"},
            "glossary": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["topic", "glossary"],
        "additionalProperties": False,
    },
}


def _summarize(client, source):
    text = " ".join(source)[:MAX_SUMMARY_CHARS]
    try:
        r = client.chat.completions.create(
            model=MODEL,
            messages=[
                {"role": "system", "content": SUMMARY_SYSTEM},
                {"role": "user", "content": text},
            ],
            response_format={"type": "json_schema", "json_schema": SUMMARY_SCHEMA},
            reasoning_effort="medium",
            max_completion_tokens=4000,
        )
        return json.loads(r.choices[0].message.content)
    except Exception as e:
        console.print(f"[yellow]summary failed: {e}[/yellow]")
        return {"topic": "", "glossary": []}


# ---------- 2) تصليح الدفعات ----------
SYSTEM = """You are a STRICT transcript proofreader. The DEFAULT is NO CHANGE.
You get: the video topic, a glossary of correct terms, context_before and context_after
(read-only, NEVER change them), and "tokens" as {"i": index, "w": word}.
Use the context and glossary to decide whether a token is a real recognition error.
Return ONLY tokens that need a fix.

Allowed fixes (field "kind"):
1. "to_latin": an Arabic-script token that is clearly the phonetic Arabic spelling of an
   English/foreign term (tech terms, brands, names) and should be in Latin letters,
   e.g. بايثون -> Python. Never use it for real Arabic words.
2. "spelling": a clear misspelling of the SAME word (small character fix).
3. "punctuation": punctuation or letter case only.

Forbidden: synonyms, paraphrasing, dialect or grammar changes, translating anything,
adding diacritics, merging/splitting tokens, changing numbers, guessing unclear speech.
A word that is valid in context must NOT be changed, even if you would phrase it differently.
Set "confidence" to "high" only if the fix is obviously correct from context; otherwise "low".
"from" must be copied exactly. "to" must be a single token with no spaces."""

SCHEMA = {
    "name": "transcript_changes",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {
            "changes": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "i": {"type": "integer"},
                        "from": {"type": "string"},
                        "to": {"type": "string"},
                        "kind": {"type": "string", "enum": ["to_latin", "spelling", "punctuation"]},
                        "confidence": {"type": "string", "enum": ["high", "low"]},
                    },
                    "required": ["i", "from", "to", "kind", "confidence"],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["changes"],
        "additionalProperties": False,
    },
}


def _core(s):
    return re.sub(r"[\W_]+", "", s).lower()


def _is_allowed(orig, new, kind):
    new = new.strip()
    if not new or re.search(r"\s", new):
        return False
    if _core(orig) == _core(new):
        return True
    orig_ar, new_ar = bool(ARABIC.search(orig)), bool(ARABIC.search(new))
    if kind == "to_latin":
        return orig_ar and bool(LATIN.search(new)) and not new_ar
    if kind == "spelling":
        if orig_ar != new_ar:
            return False
        return difflib.SequenceMatcher(None, _core(orig), _core(new)).ratio() >= MIN_SIMILARITY
    return False


def _correct_chunk(client, source, start, end, summary):
    tokens = source[start:end]
    request = {
        "topic": summary["topic"],
        "glossary": summary["glossary"],
        "context_before": source[max(0, start - CONTEXT):start],
        "tokens": [{"i": start + k, "w": t} for k, t in enumerate(tokens)],
        "context_after": source[end:end + CONTEXT],
    }

    for _ in range(RETRIES + 1):
        try:
            r = client.chat.completions.create(
                model=MODEL,
                messages=[
                    {"role": "system", "content": SYSTEM},
                    {"role": "user", "content": json.dumps(request, ensure_ascii=False)},
                ],
                response_format={"type": "json_schema", "json_schema": SCHEMA},
                reasoning_effort="medium",
                max_completion_tokens=8000,
            )
            changes = json.loads(r.choices[0].message.content)["changes"]
            break
        except Exception as e:
            console.print(f"[yellow]chunk at {start} failed: {e}[/yellow]")
    else:
        return tokens, 0, 0

    out, applied, rejected = list(tokens), 0, 0
    for c in changes:
        k = c["i"] - start
        if (
            c["confidence"] != "high"
            or not (0 <= k < len(tokens))
            or tokens[k].strip() != c["from"].strip()
            or not _is_allowed(tokens[k], c["to"], c["kind"])
        ):
            rejected += 1
            continue
        out[k] = c["to"].strip()
        applied += 1
    return out, applied, rejected


def correct_transcript(client, words):
    source = [w["word"] for w in words]
    if not source:
        return words

    result, ok, bad = [], 0, 0
    with console.status("[cyan]✍️ Reviewing transcript...[/cyan]"):
        summary = _summarize(client, source)
        for s in range(0, len(source), CHUNK):
            e = min(s + CHUNK, len(source))
            out, a, r = _correct_chunk(client, source, s, e, summary)
            result.extend(out)
            ok += a
            bad += r

    console.print(f"[green]✔ Done: {ok} fixes applied, {bad} rejected.[/green]")
    return [dict(w, word=t) for w, t in zip(words, result)]