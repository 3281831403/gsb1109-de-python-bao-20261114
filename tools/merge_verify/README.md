# merge_verify — proofreading merge end-to-end check

This directory verifies the three-way proofreading merge (`SSAFile.merge_revisions`,
`--merge` in the CLI) against something other than the merge code itself:

* `verify_merge.py` reads the delivered SRT with an independent, standard-library
  parser and checks **line order, text and times** against the JSON merge report.
  It then rasterizes both the delivered file and an independently built
  reference with the real **libass** renderer in FFmpeg, and requires matching
  frame fingerprints at every sentence midpoint and every seam. A file that
  merely "still displays something" fails here.
* `run_merge_verify.py` drives the real CLI over synthetic fixtures and checks:
  independent read-back + render, per-field author **and version** attribution,
  an edit made in the half another reviewer split off, a conflict localized to
  its original sentence while the rest still publishes, input-order invariance,
  duplicate-import stability, and **negative controls** (naive overwrite, split
  losing the other reviewer's edit, swapped-but-displayable text, 1 ms timing
  shift, truncated split half) which must all be rejected.

## Run

```bash
# from the repository root
python -I tools/merge_verify/run_merge_verify.py --workdir artifacts/merge_verify
```

Exit code 0 means every check passed; results are in
`artifacts/merge_verify/summary.json` and each scenario's report/verify JSON.
Nothing outside `--workdir` is written.

Requirements: `ffmpeg` with `--enable-libass` (checked at runtime). The tools
never import `pysubs2`; they only need the merged SRT and the report.

## Verify an existing merge by hand

```bash
python -I tools/merge_verify/verify_merge.py --merged merged.srt --report report.json
```
