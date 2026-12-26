---
type: concept
tags: [ece, search]
---

# Token-level search

The normal search keeps one vector for each piece of a note. Token-level search keeps one for each word and compares them one by one, which can help with questions about small details. It needs PyTorch, much more memory and a larger index, so it is optional.

How to turn it on: `ECE-MULTI-VECTOR-UPGRADE.md` in the main folder. What it needs: [[Hardware-Profile]].

#ece
