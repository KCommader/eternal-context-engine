---
type: concept
tags: [ece, hardware]
---

# Hardware profile

ECE runs on an ordinary laptop, without a graphics card or PyTorch. The embedding model is the part that needs memory and time; `config.yaml` lets you choose a larger or a smaller one.

At startup the engine measures processor and memory. The optional steps in [[Multi-Vector-Assimilation]] only turn on when the computer is strong enough and their packages are installed.

#ece
