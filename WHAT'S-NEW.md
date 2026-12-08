# Vibecap New Features

- New styles.
- Strict automatic transcript correction with Groq's `GPT-OSS-120B`.
- Preserves subtitle word timings (one-to-one token mapping, no merging or splitting).
- Use `--no-correct-text` to skip correction.

---

# Transcript correction system

Correction is **conservative by default**: a word stays unchanged unless a fix is clearly needed.

**How it works**
- The transcript is reviewed in chunks, and the model returns only the words that need a fix.
- Every suggested change is validated in code before it is applied. Invalid changes are rejected and Whisper's original word is kept.

**Allowed fixes**
- **Foreign terms:** an Arabic-script word that is a phonetic spelling of an English term is restored to Latin letters (e.g. `بايثون` → `Python`).
- **Spelling:** clear recognition misspellings, only within the same script and above a similarity threshold.
- **Punctuation and letter case.**

**Never allowed**
- Translation, paraphrasing, synonyms, or dialect changes.
- Changing English words into Arabic.
- Merging, splitting, adding, or removing words.

**Reliability**
- Failed or malformed model responses fall back to the original text instead of crashing.
- A summary of applied and rejected fixes is printed after each run.

**Known limitation**
- Multi-word terms (e.g. "جيت هب" → `GitHub`) are not merged, to keep word timings intact.