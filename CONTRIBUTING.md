# Contributing

Issues and pull requests are welcome.

- Keep it light: the normal install must work without PyTorch, a graphics card or an account.
- Markdown is the source of truth; the index can always be rebuilt from it.
- Changes to search need numbers: say which questions you tested and how the results changed.
- A new entry in `engine/ready_models.py` needs an exact revision, the SHA-256 of each file and a license that allows redistribution of results.
- Run `.venv/bin/python -m pytest tests` and `.venv/bin/python engine/omniscience.py doctor` before you open the pull request.
- Never include personal notes, real names, keys or paths from your computer. See [TEMPLATE_POLICY.md](TEMPLATE_POLICY.md).

By contributing you accept the terms for contributors in [LICENSE](LICENSE).
