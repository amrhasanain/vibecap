import json
import re
import difflib
from rich.console import Console

console = Console()
MODEL = "openai/gpt-oss-120b"
CHUNK = 150            # كلمات بتتصلّح في كل طلب
CONTEXT = 40           # كلمات قبل/بعد للقراءة فقط
RETRIES = 2
MAX_SUMMARY_CHARS = 15000
MAX_CHANGED_RATIO = 0.45   # لو الموديل غيّر أكتر من كده من الجزء، نرفض الجزء كله
MAX_BLOCK = 8              # أقصى عدد كلمات في تعديل واحد
DEBUG = True               # يطبع كل تعديل واتقبل/اترفض

SUMMARY_SYSTEM = (
    "You read a full video transcript (auto-generated, may contain recognition errors). "
    "Return the video's topic in one sentence and a glossary of proper nouns, brand names, "
    "and technical terms that appear in it, written in their correct spelling "
    "(Latin letters for foreign terms). Only include terms you are confident about. "
    'Reply with JSON only: {"topic": "...", "glossary": ["..."]}'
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

SYSTEM = """You fix errors in an automatic speech-recognition transcript. The audio was sometimes unclear,
so some words are wrong: garbled, unrelated to the sentence, or Arabic spellings of English terms.
You get: the video topic, a glossary of correct spellings, context_before and context_after
(read-only, do NOT output them), and "text" = the part you must fix.
Return the corrected "text".

Rules:
- If a word makes no sense in its sentence or in the topic, replace it with the word the speaker most
  likely meant. Use the context and the glossary.
- English/foreign terms and brand names must be in Latin letters, spelled as in the glossary
  (e.g. "فايب كاب" -> "VibeCap"). Several wrong tokens can become one term.
- Keep the speaker's dialect and wording. Do not paraphrase, translate, add or remove ideas,
  add diacritics, or change numbers.
- Keep the same order and about the same number of words. Keep punctuation unless a fix needs it.
- If nothing is wrong, return the text unchanged.
Reply with JSON only: {"text": "<corrected text>"}"""

SCHEMA = {
    "name": "fixed_text",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "required": ["text"],
        "additionalProperties": False,
    },
}


def _ask(client, system, payload, schema, max_tokens):
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]
    last = None
    for fmt in ({"type": "json_schema", "json_schema": schema}, {"type": "json_object"}):
        try:
            r = client.chat.completions.create(
                model=MODEL,
                messages=messages,
                response_format=fmt,
                reasoning_effort="medium",
                max_completion_tokens=max_tokens,
            )
            content = r.choices[0].message.content
            if not content:
                raise ValueError(f"empty response (finish_reason={r.choices[0].finish_reason})")
            return json.loads(content)
        except Exception as e:
            last = e
    raise last


def _summarize(client, source, hint):
    terms = [t.strip() for t in re.split(r"[,\n،]", hint) if t.strip()]
    try:
        s = _ask(client, SUMMARY_SYSTEM, {"transcript": " ".join(source)[:MAX_SUMMARY_CHARS]}, SUMMARY_SCHEMA, 8000)
        topic, glossary = s.get("topic", ""), list(s.get("glossary", []))
    except Exception as e:
        console.print(f"[yellow]summary failed: {e}[/yellow]")
        topic, glossary = "", []
    for t in terms:                      # مصطلحاتك أنت ليها الأولوية
        if t not in glossary:
            glossary.insert(0, t)
    return {"topic": topic, "glossary": glossary}


def _core(s):
    return re.sub(r"[\W_]+", "", s).lower()


def _fix_chunk(client, source, start, end, summary):
    old = source[start:end]
    payload = {
        "topic": summary["topic"],
        "glossary": summary["glossary"],
        "context_before": " ".join(source[max(0, start - CONTEXT):start]),
        "text": " ".join(old),
        "context_after": " ".join(source[end:end + CONTEXT]),
    }

    new = None
    for _ in range(RETRIES + 1):
        try:
            new = _ask(client, SYSTEM, payload, SCHEMA, 16000)["text"].split()
            break
        except Exception as e:
            console.print(f"[yellow]chunk at {start} failed: {e}[/yellow]")
    if new is None:
        return []

    if not (0.6 * len(old) <= len(new) <= 1.4 * len(old)):
        console.print(f"[yellow]chunk at {start} rejected: word count {len(old)} -> {len(new)}[/yellow]")
        return []

    ops = difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes()
    edits, changed = [], 0
    for tag, i1, i2, j1, j2 in ops:
        if tag != "replace":             # لا نضيف ولا نحذف كلام، بس نستبدل
            continue
        if (i2 - i1) > MAX_BLOCK or (j2 - j1) > MAX_BLOCK:
            if DEBUG:
                console.print(f"[dim]✗ block too big: {' '.join(old[i1:i2])}[/dim]")
            continue
        changed += i2 - i1
        edits.append((start + i1, start + i2, new[j1:j2]))

    if changed > MAX_CHANGED_RATIO * len(old):
        console.print(f"[yellow]chunk at {start} rejected: {changed}/{len(old)} words changed[/yellow]")
        return []

    if DEBUG:
        for a, b, n in edits:
            console.print(f"[green]✓ {' '.join(source[a:b])} → {' '.join(n)}[/green]")
        console.print(f"[dim]chunk {start}-{end}: {len(edits)} edits[/dim]")
    return edits


def _apply(words, edits):
    by_start = {a: (b, n) for a, b, n in edits}
    out, i = [], 0
    while i < len(words):
        if i not in by_start:
            out.append(words[i])
            i += 1
            continue
        j, new = by_start[i]
        if len(new) == j - i:            # نفس العدد: كل كلمة تاخد توقيتها
            for k, t in enumerate(new):
                out.append(dict(words[i + k], word=t))
        else:                            # دمج/تقسيم: نوزّع التوقيت على حسب طول الكلمة
            t0, t1 = words[i]["start"], words[j - 1]["end"]
            weights = [max(1, len(_core(t))) for t in new]
            total, acc = sum(weights), 0
            for t, w in zip(new, weights):
                s = t0 + (t1 - t0) * acc / total
                acc += w
                e = t0 + (t1 - t0) * acc / total
                out.append(dict(words[i], word=t, start=round(s, 3), end=round(e, 3)))
        i = j
    return out


def correct_transcript(client, words, hint=""):
    """hint: مصطلحات الفيديو بتاعتك مفصولة بفواصل، مثلًا "VibeCap, Whisper, Groq, GPT-OSS" """
    source = [w["word"] for w in words]
    if not source:
        return words

    edits = []
    with console.status("[cyan]✍️ Reviewing transcript...[/cyan]"):
        summary = _summarize(client, source, hint)
        if DEBUG:
            console.print(f"[dim]topic: {summary['topic']} | glossary: {summary['glossary']}[/dim]")
        for s in range(0, len(source), CHUNK):
            edits += _fix_chunk(client, source, s, min(s + CHUNK, len(source)), summary)

    n = sum(b - a for a, b, _ in edits)
    console.print(f"[green]✔ Done: {len(edits)} edits ({n} words changed).[/green]")
    return _apply(words, edits)