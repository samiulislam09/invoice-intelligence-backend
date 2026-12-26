# AI prompts and disclosure

## AI in the product
Gemini (`gemini-3.5-flash-lite`, free tier) is called only for invoices where the rules left a gap or were unsure.
If Gemini fails or its daily quota is used up, and a Groq key is set, Groq (`qwen/qwen3.8-27b`) gets the same prompt plus a description of the
JSON format (`GROQ_FORMAT`), one invoice at a time with at most 6,000 characters of text. Its answers go through the same checks. Its accuracy was not measured.

- **Prompt:** [`app/extract/prompt.md`](../app/extract/prompt.md), used word for word.
- **Input:** the prompt, then up to five invoices, each as `<document id="...">` with page numbers and text. For scans of up
  to two pages that were not read clearly (OCR confidence below 0.9), one page image is added.
- **Output:** a JSON schema (`SCHEMA` in [`app/extract/llm.py`](../app/extract/llm.py)). Each field is `null`, or a
  `value` with the exact `quote` and `page` it came from.
- **Settings:** low thinking level, and `store: false` so Google keeps no copy for later retrieval. The free tier's terms
  on using content to improve products still apply.

**How invented values are kept out.** An answer is accepted only if all of this holds:
1. The quote occurs in the text of the document, or a page image was sent and the quote was read from it.
2. The value occurs in the quote (compared as a number, date, currency or name).
3. The rules had nothing, or were unsure. If a confident rule disagrees, the rule's value stays and is flagged. Only when the
   model saw the image of a poor scan is its value used instead, and that is flagged too.

On a scan the text itself may be misread, so a value Gemini fills in there always goes to review. Its agreement with the rules
raises confidence only if it saw the image, because then it is a second, independent reading. An
ambiguous date is never settled by the model.

A small embedding model (`BAAI/bge-small-en-v1.5`) runs locally for semantic search.

## AI in the development
This project was built with **Claude Code (Claude Opus 5.6)**. Working from the assignment text, it proposed the design and
wrote the code, interface, tests, evaluation and documentation. The candidate chose the approach (rules first, Gemini free tier), the
folder layout and the commit structure.

Main instructions given by the candidate:
> *(the assignment text)* … make two file named frontend and backend. put every file there. and on every step i want to commit

> can i use anything for free and it should be fast.

> yes, go with rules first and gemini free tier

> i want to commit per task

> i want to push two repo separetely

> can you make the full design in light theme. i dont like the dark theme.

> can you make the design more perfect. you can use shadcn for design.

> i think excel processing is not working. can you preview it and fix.

> okay make a login and signup for it.

> yes, look up the SROIE dataset … yes, download it and run the test

> can i improve the percentage of accuracy … how i can make it more perfect? … yes, do all of them and run the test again

> can you please test the internal features and find if there any mismatch. add end to end test for everything.

The candidate also gave the assignment text again and asked more than once for a check of what was missing.
