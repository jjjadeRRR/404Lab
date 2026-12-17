# Repeatable DM-404 trials and fault reports

Run from the repository root with your own inputs. Keep reports in a local `private/` folder. `stress` and `audio-diff` use the [stand](STAND.md) and temporary drive overlays. These are **[EMULATOR]** results, not tests of the physical unit. Use images with the stock main-page word and, for stress, the stock heap layout. No install or flashing is involved.

## Profile one boot

```sh
python -m lab404 stress inputs/stock-5.52/SP404MKII_APP1.bin --drive inputs/project-drive.img --step PAD1 --step PAD2 --repeat 10 --require-audio 1 --min-biggest 65536 --svg private/heap.svg > private/run.json
```

The first sample (iteration and step zero) is the baseline. Each subsequent sample records elapsed seconds, the raw page word, free bytes, largest contiguous free piece (`biggest`), free piece count, and stereo audio during the action. The SVG plots the first two byte counts against time. Use a new SVG filename. Look for a shrinking largest block even if total free space stays flat. Sampling between actions can miss brief peaks; a changing heap can invalidate a walk. A trend alone does not establish a leak.

Each `--step` is a press, a chord like `SHIFT+PAD14`, or a signed VALUE turn like `~1`. End the route where the next repetition should start: neither the machine nor the drive resets between repetitions. Use `--sd IMAGE` for an SD overlay. At most 10,000 actions per run. Supply `--require-audio N` for each one-based step that must produce nonzero PCM. Without this option, silence is allowed. A stalled stream, invalid snapshot, unmet audio requirement or largest piece below the threshold stops the run (exit 1). Check `failure` and the last sample. Exit 0 means the checks passed, **not** that a particular menu was reached or that a file was imported. Audio from a previous action can carry over.

## Compare levels on two fresh boots

```sh
python -m lab404 audio-diff inputs/stock-5.52/SP404MKII_APP1.bin out/demo-1/SP404MKII_APP1.bin --drive inputs/project-drive.img --step PAD1 --step PAD2 --tolerance 0
```

Use a project with audible pads. Compare the base with itself first to assess timing variability. Each boot starts with a fresh overlay. Exit 0 requires matching per-channel absolute peaks within tolerance (signed 16-bit PCM units) and non-silent reference windows. Losing or gaining a channel is a change regardless of tolerance. Exit 1 means a change; exit 2 means inconclusive (silent reference, missing stream without another detected change) or a setup error. Check individual verdicts. Frame counts, RMS and counts at the two PCM rails are diagnostic, not compared: window lengths depend on scheduling. This is a level check, not sample equality, phase or listening quality. No PCM is saved.

## Decode a photographed fault screen offline

```sh
python -m lab404 crash --pc 81000018 --lr 81000041 --cfsr 00008200 --bfar 00000004 --manifest out/demo-1/manifest.json
```

These are illustrative hex words. Copy the last line as `--bfar`, `--mmfar` or `--hfsr` according to its label. Address registers are only interpreted if their validity bit is set. The optional manifest must come from the exact build; check the candidate hash independently. The nearest preceding symbol in the same payload or flash range can be data, not a function. LR can be a return address or an exception-return token. An imprecise fault may have originated before PC. No device or emulator is needed for this command.

## Live preview

In `lab404 gui`, load an APP1 and open **Diagnostics**. The chart keeps the last 120 heap snapshots (about one per second) on a scale from zero to the whole pool. The L/R bars show peak PCM levels before local volume or mute. Silence means frames arrived with zero samples; No stream means no complete frame arrived in that window.

Release all controls, click **Record**, use the panel or keyboard, then **Stop**. Choose 1–100 repeats and click **Replay ×**. Replay sends the same button edges, VALUE turns and CTRL positions to the running machine, including the pauses before and after the actions. Timing depends on GUI scheduling. Leave the controls alone during replay and end the sequence where the next loop should begin. Stop releases replay contacts. Replay does not check the screen, reset firmware state or confirm an import. Recordings are in memory only (up to 10,000 input events); closing Diagnostics or restarting clears them.
