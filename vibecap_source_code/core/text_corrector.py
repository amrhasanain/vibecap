import json

from rich.console import Console  # type: ignore[import-not-found]

console = Console()
MODEL = "openai/gpt-oss-120b"


def correct_transcript(client, words):
    """Correct transcript wording while retaining Whisper's word timings."""
    source_words = [word["word"] for word in words]
    if not source_words:
        return words

    with console.status(
        f"[cyan]✍️ Reviewing all {len(source_words)} words with Groq GPT-OSS 120B...[/cyan]"
    ):
        response = client.chat.completions.create(
            model=MODEL,
            messages=[
                {
                    "role": "system",
                    "content": (
                        "You are a careful transcript editor. Correct clear speech-recognition "
                        "mistakes, misspellings, and punctuation using the context of the entire "
                        "video transcript. Preserve the original language, meaning, order, and "
                        "word count. Do not translate, paraphrase, add or remove words, or "
                        "guess unintelligible speech. Keep each corrected token in its original "
                        "position; punctuation may be attached to tokens. Return only the "
                        "requested JSON."
                    ),
                },
                {
                    "role": "user",
                    "content": "Review the complete video transcript as one context. Correct the word tokens:\n"
                    + json.dumps(source_words, ensure_ascii=False),
                },
            ],
            response_format={
                "type": "json_schema",
                "json_schema": {
                    "name": "corrected_transcript",
                    "strict": True,
                    "schema": {
                        "type": "object",
                        "properties": {
                            "words": {
                                "type": "array",
                                "items": {"type": "string"},
                            }
                        },
                        "required": ["words"],
                        "additionalProperties": False,
                    },
                },
            },
        )

    content = response.choices[0].message.content
    corrected = json.loads(content)["words"]
    if len(corrected) != len(words) or any(not isinstance(token, str) or not token.strip() for token in corrected):
        raise ValueError("The correction model changed the transcript's word count or returned an empty word.")

    result = [dict(word, word=token.strip()) for word, token in zip(words, corrected)]
    console.print("[green]✔ Transcript review complete.[/green]")
    return result
