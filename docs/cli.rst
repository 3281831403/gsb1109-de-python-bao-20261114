Using pysubs2 from the Command Line
===================================

Do you want to convert subtitle files from one format to another, or do simple retiming?
You can use pysubs2 CLI, which is accessible through the ``pysubs2`` command installed
along with the library. Alternatively, the CLI can also be invoked by executing the pysubs2 module:
``python -m pysubs2``.

See ``pysubs2 --help`` for usage. Here are some examples::

    pysubs2 --to srt *.ass
    pysubs2 --to srt --clean *.ass
    pysubs2 --to microdvd --fps 23.976 *.ass
    pysubs2 --shift 0.3s *.srt
    pysubs2 --shift 0.3s <my_file.srt >retimed_file.srt
    pysubs2 --shift-back 0.3s --output-dir retimed *.srt
    pysubs2 --transform-framerate 25 23.976 *.srt

For formats other than SubStation, comment and drawing lines will be skipped. If you'd like a bit more
aggressive skipping, try the ``--clean`` option, which will also try to skip karaoke and duplicated lines.

To handle SRT files with mixed HTML ``<tags>`` and SubStation ``{\tags}``, you can use these options:
``--srt-keep-html-tags --srt-keep-ssa-tags``.

.. warning::

    By default, the script works in-place; original files are overwritten. You can use the ``-o/--output-dir``
    option to specify output directory or process files in UNIX pipe fashion (``pysubs2 <infile >outfile``).

Merging proofread revisions
---------------------------

If several proofreaders worked on the same subtitle file, pass the original file as input and each
complete revised copy with ``--merge AUTHOR=FILE``. The original is the common reference; unchanged
fields are taken from it, so a timing-only revision never reverts another reviewer's text edits::

    pysubs2 --merge 甲=retimed.srt --merge 乙=proofread.srt --merge 丙=split.srt \
            --merge-report report.json original.srt

An optional ``@VERSION`` serves as an explicit revision version label
(``--merge 乙=proofread-v2.srt@v2``). Without one, the version is a content digest, so importing
the same edited copy twice does not create a second version.

Splitting one subtitle into several is supported: an edit from another reviewer is placed in the
split event which uniquely contains it. An edit at a split boundary, where several destinations
are possible, is not guessed and is listed under ``unresolved``. The JSON report records, for every
original sentence, its time range and text, the merged events, and which reviewer (and version)
supplied each field; conflicts name the exact original span and the competing values, so the
subtitle can be published while only the disputed spot is sent back for a decision::

    {
      "authors": ["甲", "乙", "丙"],
      "versions": {"甲": "r2", "乙": "p1", "丙": "s1"},
      "groups": [
        {
          "base_index": 0,
          "base_span": {"start": 0, "end": 2000},
          "base_text": "今天天气很好我们出去玩吧",
          "split_by": "丙",
          "authors": ["甲", "乙", "丙"],
          "timing_authors": ["甲"],
          "text_authors": ["乙", "丙"],
          "events": [...],
          "edits": [...]
        }
      ],
      "unresolved": [],
      "conflicts": [],
      "inserted": []
    }

A conflict on one sentence does not block the rest of the file. Use ``--merge-strict`` to get a
non-zero exit status when a merge leaves conflicts or unresolved changes; the merged output and the
report are still written either way.

.. note::

    ``--merge`` processes exactly one input file and may be combined with the usual output options,
    such as ``--to``, ``--output-dir`` and ``--clean``. The merged subtitles are written to the normal
    output; the JSON report is only written when ``--merge-report`` is given.

CLI parameters
--------------

.. use program-output directive here when we figure out how to make it work on readthedocs

::

    usage: pysubs2 [-h] [-v] [-f {srt,ass,ssa,microdvd,json,mpl2,tmp,vtt}] [-t {srt,ass,ssa,microdvd,json,mpl2,tmp,vtt}] [--input-enc ENCODING] [--output-enc ENCODING] [--enc-error-handling {strict,surrogateescape}] [--fps FPS] [-o DIR] [--clean] [--verbose] [--merge AUTHOR=FILE[@VERSION]] [--merge-report FILE] [--merge-strict]
                   [--shift TIME | --shift-back TIME | --transform-framerate FPS1 FPS2] [--srt-keep-unknown-html-tags] [--srt-keep-html-tags] [--srt-keep-ssa-tags] [--sub-no-write-fps-declaration]
                   [FILE ...]

    The pysubs2 CLI for processing subtitle files.
    https://github.com/tkarabela/pysubs2

    positional arguments:
      FILE                  Input subtitle files. Can be in SubStation Alpha (*.ass, *.ssa), SubRip (*.srt), MicroDVD (*.sub) or other supported format. When no files are specified, pysubs2 will work as a pipe, reading from standard input and writing to standard output.

    options:
      -h, --help            show this help message and exit
      -v, --version         show program's version number and exit
      -f {srt,ass,ssa,microdvd,json,mpl2,tmp,vtt}, --from {srt,ass,ssa,microdvd,json,mpl2,tmp,vtt}
                            By default, subtitle format is detected from the file. This option can be used to skip autodetection and force specific format. Generally, it should never be needed.
      -t {srt,ass,ssa,microdvd,json,mpl2,tmp,vtt}, --to {srt,ass,ssa,microdvd,json,mpl2,tmp,vtt}
                            Convert subtitle files to given format. By default, each file is saved in its original format.
      --input-enc ENCODING  Character encoding for input files. By default, UTF-8 is used for both input and output.
      --output-enc ENCODING
                            Character encoding for output files. By default, it is the same as input encoding. If you wish to convert between encodings, make sure --input-enc is set correctly! Otherwise, your output files will probably be corrupted. It's a good idea to back up your files or use the -o
                            option.
      --enc-error-handling {strict,surrogateescape}
                            Character encoding error handling for input and output. Defaults to 'surrogateescape' which passes through unrecognized characters to output unchanged. Use 'strict' if you want the command to fail when encountering a character incompatible with selected input/output encoding.
      --fps FPS             This argument specifies framerate for MicroDVD files. By default, framerate is detected from the file. Use this when framerate specification is missing or to force different framerate.
      -o DIR, --output-dir DIR
                            Use this to save all files to given directory. By default, every file is saved to its parent directory, ie. unless it's being saved in different subtitle format (and thus with different file extension), it overwrites the original file.
      --clean               Attempt to remove non-essential subtitles (eg. karaoke, SSA drawing tags), strip styling information when saving to non-SSA formats
      --verbose             Print misc logging
      --shift TIME          Delay all subtitles by given time amount. Time is specified like this: '1m30s', '0.5s', ...
      --shift-back TIME     The opposite of --shift (subtitles will appear sooner).
      --transform-framerate FPS1 FPS2
                            Multiply all timestamps by FPS1/FPS2 ratio.

    proofreading merge:
      --merge AUTHOR=FILE[@VERSION]
                            Merge a proofread revision of the input file. May be repeated, once per reviewer. The input file is the common original; unchanged fields are taken from it, so a timing-only revision cannot revert another reviewer's text edits.
      --merge-report FILE   Write the merge report (provenance per original sentence, unresolved changes, conflicts) as JSON. Only valid with --merge.
      --merge-strict        Exit with an error status when the merge leaves conflicts or unresolved changes.

    optional arguments (SRT):
      --srt-keep-unknown-html-tags
                            (input) do not strip unrecognized HTML tags
      --srt-keep-html-tags  (input) do not convert HTML tags to SubStation internally, this implies --srt-keep-unknown-html-tags
      --srt-keep-ssa-tags   (output) do not convert/strip SubStation tags for output

    optional arguments (MicroDVD):
      --sub-no-write-fps-declaration
                            (output) omit writing FPS as first zero-length subtitle

    usage examples:
      python -m pysubs2 --to srt *.ass
      python -m pysubs2 --to srt --clean *.ass
      python -m pysubs2 --to microdvd --fps 23.976 *.ass
      python -m pysubs2 --shift 0.3s *.srt
      python -m pysubs2 --shift 0.3s <my_file.srt >retimed_file.srt
      python -m pysubs2 --shift-back 0.3s --output-dir retimed *.srt
      python -m pysubs2 --transform-framerate 25 23.976 *.srt

