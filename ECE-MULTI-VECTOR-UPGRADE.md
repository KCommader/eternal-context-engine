# Reranker and token-level search (optional)

ECE's normal search (meaning + exact words + section titles) needs neither PyTorch nor a graphics card. Two extra steps exist for strong computers. Both re-order the best results of the normal search; they do not replace it.

| Step | What it does | Cost |
|---|---|---|
| **Reranker** | A second model reads the question together with each of the best results and scores them again | about 1 GB more memory, slower answers |
| **Token-level search** (MaxSim, as in ColBERT) | Compares each word of the question with each word of a note, instead of one vector per piece | one vector per word: a much larger index and a much longer first read |

## Turning them on

```bash
.venv/bin/pip install -r engine/requirements-power.txt
```

- **Token-level search** turns on by itself when the computer is strong enough (`status` and the log show the detected profile), and fills in older notes in the background. It loads the model through PyTorch, so the engine uses much more memory. `OMNI_DISABLE_MULTI_VECTOR=1` keeps it off.
- **Reranker**: also set `search.rerank_enabled: true` in `vault/config.yaml`.

Restart the engine afterwards. To go back, uninstall `sentence-transformers` or set the options off.

Try your own questions with and without them before keeping them on: on a small vault the difference can be zero.
