# openjail-llm measurements

Measured with the images built from this repository (llama.cpp b12124, `8bed7cf`; the one-card section below is on v1.1.0; the current pin is v1.1.1). Hosts are described by their
hardware. Model unless noted: Qwen3.8-27B Q8_0, 29.0 GB, a "fused" GGUF that keeps the MTP block, with its F16 vision
projector (0.9 GB). Speeds are llama-server's own `timings` (or llama-bench), tokens per second.

## Two RX 7900 XTX (24 GB each, ROCm, PCIe, no peer access)

Ryzen 7 7800X3D, 30 GB RAM; GPU0 also drives the display. ROCm 10.0 image, `gfx1100`.

### Configurations (2026-11-06/07)

| Setup | Generation (prose) | Prefill | Context that fits |
|---|---|---|---|
| layer split, q8_0 KV | 20-23 | | 262K, 42.7 GB VRAM |
| layer split + MTP | 42 | 1243 (23K prompt) | 262K (GPU1 ~1.4 GB free) |
| tensor split 1:1 + MTP, f16 KV | 58-65 (68-78 summarising at 23K) | 941 (23K prompt) | 240K (GPU0 ~0.6 GB free) |
| tensor split 1:1 + MTP, f16 KV, vision | 63-68 | 497-544 (image prompt) | 224K (0.85-0.92 GB free per card) |
| **tensor split 1:1 + MTP, q8_0 KV, vision** | **52-63** | **531-534 (image prompt)** | **262K (3.1 / 2.5 GB free)** |

The last line is the reference configuration (`qwen38-fast` in `llm.example.toml`): ctx 262144, 1 slot, q8_0 KV,
tensor split 1:1, MTP, projector with `image_min_tokens = 1024`, `HIP_VISIBLE_DEVICES = "1,0"`.

- **MTP** (`--spec-type draft-mtp`): about 2.5 tokens per step at 50% acceptance on prose, 60% on image descriptions;
  +1.6 GB VRAM.
- **Tensor split vs layer split:** about 25% less prefill (no peer access: partial results cross PCIe at every layer)
  and about 1.5x the generation. The prompt cache makes most agent prefills small, so tensor split is the better trade.
- **q8_0 vs f16 KV (224K + vision + MTP):** 3.0 / 2.5 GB freed per card, speed equal within noise at short context
  (image prompt 534 vs 542 t/s; generation 57-63 vs 54-62).
- **Load:** 21 s from the page cache, 36 s from disk. **Unload** (process end) gives all VRAM back: 27 MB on GPU1,
  1.2 GB on GPU0 (the desktop).
- **Uneven `--tensor-split`** (47/53, 49.5/50.5, 49.9/50.1): out of memory on device 1. Attention and its KV cache are
  split in whole KV heads (4 for this model), rounding down, so any uneven ratio moves a whole head to one card on
  half the attention layers (+25% KV there). Only 1:1 works for this model.

### Vision

- 1536x1024 three-panel character sheet: described correctly. 1553 prompt tokens (1536 for the image: one token per
  32x32 pixels), 2.9 s including encoding, then 68 t/s.
- The projector and its buffers (~1.4 GB) go to the first device: GPU0 had 0.4 GB free at 200K, GPU1 3.1 GB. With
  `HIP_VISIBLE_DEVICES = "1,0"` (device 0 = GPU1), 1.7 GB free on each card at 200K, same speed.
- `image_min_tokens = 1024`: a 512x512 image goes from 256 to 1024 tokens (prompt 2.0 s), description correct.

### Parallel slots (`parallel = 4`, 128K, tensor split + MTP + vision)

| Concurrent requests | Each | Aggregate |
|---|---|---|
| 1 | 57 | 57 |
| 4 | 31-39 | ~115 |
| 5 | 30-37, the fifth waits for a slot then runs at 52 | ~92 |

MTP stays active in every slot (40-45% acceptance). Each slot keeps its own prompt cache.

### Long context (reference configuration)

- 214,017-token prompt (log lines, one fact hidden in the middle): prefilled in 353 s (606 t/s average, GPU0
  thermally throttled); exact recall; generation at that depth 28-29 t/s (half the short-context speed, no collapse).
- The same prompt asked again: 214,013 tokens reused from the cache, 0.36 s to first token.
- Qwen3.8 reasons before answering: with `max_tokens` 500 the answer was empty, all of it reasoning.

### llama-bench (`openjail llm bench`, no MTP, no projector)

`-sm tensor -ts 1/1 -ctk q8_0 -ctv q8_0 -fa on`, 5 repetitions, about 5 minutes of load:

| Test | Default fan curve | Steeper GPU0 fan curve |
|---|---|---|
| pp2048, depth 0 | 1023 ± 47 | 1016 ± 51 |
| tg512, depth 0 | 35.83 ± 0.09 | 35.70 ± 0.14 |
| pp2048, depth 32768 | 938 ± 4 | 939 ± 3 |
| tg512, depth 32768 | 33.82 ± 0.14 | 33.96 ± 0.05 |
| GPU0 hotspot max / clock mean | 105 °C / 2771 MHz | 105 °C / 2766 MHz |
| GPU1 hotspot max / clock mean | 75 °C / 3012 MHz | 76 °C / 3007 MHz |

GPU0 runs about 8% below GPU1's clock at its thermal limit and its 303 W power cap; tensor split runs both in
lockstep, so GPU0 sets the pace. The steeper curve (written through amdgpu overdrive) changed nothing: the fan ramp
was identical, so the curve was not in effect (not committed, or ignored by this board).

## One RX 7900 XTX (24 GB, ROCm), 2026-12-06

llama.cpp v1.1.0 (b12774). Model: Qwen3.8-27B **Q4_K_M** (16.8 GB, MTP block kept) with its F16 vision projector;
the Q8_0 (29 GB) does not fit one card. q8_0 KV, flash attention on, `parallel = 1`, MTP, `--cache-ram 18000`.
The CPU's integrated GPU (gfx1036) is also a ROCm device: select the discrete card with `HIP_VISIBLE_DEVICES`,
or llama.cpp places layers on the iGPU too and aborts ("device kernel image is invalid": the image is built for
gfx1100 only).

llama-bench (`-ngl 999 -ctk q8_0 -ctv q8_0 -fa on`, 3 repetitions, no MTP, no projector):

| Test | Result |
|---|---|
| pp2048, depth 0 | 1053 ± 11 t/s |
| tg128, depth 0 | 37.97 ± 0.01 t/s |

As fast as two cards with tensor split at Q8_0 (1099 / 36.1 t/s on this build): generation is bound by memory
bandwidth, and the Q4_K_M weights are about half the size. Hotspot 100 °C at the 303 W power cap within seconds.

Context, the same 18.8K-token prompt through llama-server:

| ctx | How it was set | Prefill | Generation (MTP) |
|---|---|---|---|
| 150,272 | `fit = true`, no `ctx` (auto-fit, 1 GiB margin) | 392 t/s, one 2K chunk took 17 s | 47 t/s, 67% accepted |
| **131,072** | **`ctx = 131072`** | **888 t/s, smooth (1028 -> 942 t/s)** | **46 t/s, 50% accepted** |

Auto-fit chose a context that left too little VRAM once requests ran (the card was not driving a display: 24,480 of
24,560 MiB free at load); the slow chunk is the driver moving buffers to system memory. 131,072 is the working
value for this model, projector and MTP on one 24 GB card.

## Three RTX 6000 Ada (48 GB each, no NVLink)

Driver 595.45, P2P available on all pairs (one pair on the same PCIe switch). Reference measured with another
engine: Q8_0, one 262K context, layer split over three cards: 28.7 t/s generation, about 87% of the ~33 t/s memory-bandwidth
ceiling for layer split.

openjail-llm, tensor split, llama-bench (no MTP), 2026-11-27:

| Setup | pp512 | tg64 |
|---|---|---|
| 2 cards, `GGML_CUDA_ALLREDUCE=none` | 2321 | 40.5 |
| 3 cards (no variable needed) | 3490 | 47.7 |

On two cards, the default exchange (NCCL: the image is built with it) hangs at warmup on this host;
`GGML_CUDA_ALLREDUCE=none` (generic exchange) works. Three cards work with the default. Layer split works either way. The third card adds
50% prefill and 18% generation.

## RTX A1000 laptop GPU (6 GB, sm_86)

Qwen3-1.7B Q8_0, 32K context, q8_0 KV, CUDA image built with `--cuda-archs "86-real"`: all layers on the GPU,
3957 MiB, 72 t/s. Same speed and VRAM with `gpu = "nvidia-host"` (no container toolkit), `nvidia` and `nvidia-cdi`.
Model switch 0.7 s; after `pause --unload`, 15 MiB used (the display server).

## CPU only

CUDA image without a driver (`gpu = "none"`), Qwen3-1.7B Q8_0: 11 t/s generation (memory-bandwidth bound).
