# data/

Small lists the pipeline reads at start. Each file is the only copy: there is no second list in the
code, and a missing or empty file stops the program with its name.

| File | What it does | Read by |
| --- | --- | --- |
| `hallucination_blocklist.txt` | Drops a subtitle card that whisper invented over music or credits ("please subscribe") | `dubtitlerr/pipeline/hallucination.py` |
| `common_proper_noun_deny.txt` | Keeps often-capitalised ordinary words ("Captain") from being proposed as names | `dubtitlerr/glossary/mine_glossary.py` |
| `extras.txt` | Skips folders such as Trailers and Deleted Scenes | `dubtitlerr/core/common.py`, `shell/lib.sh` |

To change one, edit the file: one entry per line, `#` starts a comment line. A new blocklist entry
deletes subtitle lines, so check it against real captions first and give it a test.

The English dictionary is not here. It is the `wamerican` package, which the image installs
(`WORDLIST_PATH`).
