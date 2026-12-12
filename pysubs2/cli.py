import argparse
import codecs
import logging
import re
import sys
from io import TextIOWrapper
from pathlib import Path
from textwrap import dedent
from typing import Any

from .common import VERSION
from .formats import FORMAT_IDENTIFIERS, get_file_extension
from .ssafile import SSAFile
from .time import make_time

logger = logging.getLogger(__name__)


def positive_float(s: str) -> float:
    x = float(s)
    if not x > 0:
        raise argparse.ArgumentTypeError(f"{s!r} is not a positive number")
    return x


def character_encoding(s: str) -> str:
    try:
        codecs.lookup(s)
        return s
    except LookupError:
        raise argparse.ArgumentError(None, f"unknown character encoding: {s}")


def time(s: str) -> int:
    d = {}
    for v, k in re.findall(r"(\d*\.?\d*)(ms|m|s|h)", s):
        d[k] = float(v)
    return make_time(**d)  # type: ignore


def revision(s: str) -> tuple[str, Path, str | None]:
    """
    Parse an ``AUTHOR=FILE[@VERSION]`` proofread revision argument.

    An optional ``@VERSION`` suffix labels the revision version, eg.
    ``乙=sisters-edit.srt@v2``.  Without it, a content digest is used, so two
    imports of the same edited text count as one version.
    """
    if "=" not in s:
        raise argparse.ArgumentTypeError(
            f"expected AUTHOR=FILE or AUTHOR=FILE@VERSION, got {s!r}"
        )
    author, path = s.split("=", 1)
    author = author.strip()
    if not author:
        raise argparse.ArgumentTypeError("reviewer name must not be empty")
    version = None
    if path.rfind("@") > path.rfind("/"):  # not part of a directory path
        path, version = path.rsplit("@", 1)
    if not path:
        raise argparse.ArgumentTypeError("revision path must not be empty")
    if version is not None and not version:
        raise argparse.ArgumentTypeError("revision version must not be empty")
    return author, Path(path), version


class Pysubs2CLI:
    def __init__(self) -> None:
        parser = self.parser = argparse.ArgumentParser(formatter_class=argparse.RawDescriptionHelpFormatter,
                                                       prog="pysubs2",
                                                       description=dedent("""
                                                       The pysubs2 CLI for processing subtitle files.
                                                       https://github.com/tkarabela/pysubs2
                                                       """),
                                                       epilog=dedent("""
                                                       usage examples:
                                                         python -m pysubs2 --to srt *.ass
                                                         python -m pysubs2 --to srt --clean *.ass
                                                         python -m pysubs2 --to microdvd --fps 23.976 *.ass
                                                         python -m pysubs2 --shift 0.3s *.srt
                                                         python -m pysubs2 --shift 0.3s <my_file.srt >retimed_file.srt
                                                         python -m pysubs2 --shift-back 0.3s --output-dir retimed *.srt
                                                         python -m pysubs2 --transform-framerate 25 23.976 *.srt"""))

        parser.add_argument("files", nargs="*", metavar="FILE", type=Path,
                            help="Input subtitle files. Can be in SubStation Alpha (*.ass, *.ssa), SubRip (*.srt), "
                                 "MicroDVD (*.sub) or other supported format. When no files are specified, "
                                 "pysubs2 will work as a pipe, reading from standard input and writing to standard output.")

        parser.add_argument("-v", "--version", action="version", version=f"pysubs2 {VERSION}")

        parser.add_argument("-f", "--from", choices=FORMAT_IDENTIFIERS, dest="input_format",
                            help="By default, subtitle format is detected from the file. This option can be used to "
                                 "skip autodetection and force specific format. Generally, it should never be needed.")
        parser.add_argument("-t", "--to", choices=FORMAT_IDENTIFIERS, dest="output_format",
                            help="Convert subtitle files to given format. By default, each file is saved in its "
                                 "original format.")
        parser.add_argument("--input-enc", metavar="ENCODING", default="utf-8", type=character_encoding,
                            help="Character encoding for input files. By default, UTF-8 is used for both "
                                 "input and output.")
        parser.add_argument("--output-enc", metavar="ENCODING", type=character_encoding,
                            help="Character encoding for output files. By default, it is the same as input encoding. "
                                 "If you wish to convert between encodings, make sure --input-enc is set correctly! "
                                 "Otherwise, your output files will probably be corrupted. It's a good idea to "
                                 "back up your files or use the -o option.")
        parser.add_argument("--enc-error-handling", choices=("strict", "surrogateescape"),
                            default="surrogateescape",
                            help="Character encoding error handling for input and output. Defaults to 'surrogateescape' "
                                 "which passes through unrecognized characters to output unchanged. Use 'strict' if "
                                 "you want the command to fail when encountering a character incompatible with selected "
                                 "input/output encoding.")
        parser.add_argument("--fps", metavar="FPS", type=positive_float,
                            help="This argument specifies framerate for MicroDVD files. By default, framerate "
                                 "is detected from the file. Use this when framerate specification is missing "
                                 "or to force different framerate.")
        parser.add_argument("-o", "--output-dir", metavar="DIR", type=Path,
                            help="Use this to save all files to given directory. By default, every file is saved to its parent directory, "
                                 "ie. unless it's being saved in different subtitle format (and thus with different file extension), "
                                 "it overwrites the original file.")
        parser.add_argument("--clean", action="store_true",
                            help="Attempt to remove non-essential subtitles (eg. karaoke, SSA drawing tags), "
                                 "strip styling information when saving to non-SSA formats")
        parser.add_argument("--verbose", action="store_true",
                            help="Print misc logging")

        group = parser.add_mutually_exclusive_group()

        group.add_argument("--shift", metavar="TIME", type=time,
                           help="Delay all subtitles by given time amount. Time is specified like this: '1m30s', '0.5s', ...")
        group.add_argument("--shift-back", metavar="TIME", type=time,
                           help="The opposite of --shift (subtitles will appear sooner).")
        group.add_argument("--transform-framerate", nargs=2, metavar=("FPS1", "FPS2"), type=positive_float,
                           help="Multiply all timestamps by FPS1/FPS2 ratio.")

        merge_group = parser.add_argument_group("proofreading merge")
        merge_group.add_argument("--merge", metavar="AUTHOR=FILE[@VERSION]", action="append", type=revision,
                                 help="Merge a proofread revision of the input file. May be repeated, once per "
                                      "reviewer; an optional @VERSION labels the revision version. The input file "
                                      "is the common original; unchanged fields are taken from it, so a timing-only "
                                      "revision cannot revert another reviewer's text edits.")
        merge_group.add_argument("--merge-report", metavar="FILE", type=Path,
                                 help="Write the merge report (provenance per original sentence, unresolved "
                                      "changes, conflicts) as JSON. Only valid with --merge.")
        merge_group.add_argument("--merge-strict", action="store_true",
                                 help="Exit with an error status when the merge leaves conflicts or unresolved "
                                      "changes. By default they are reported and the rest is still written.")

        extra_srt_options = parser.add_argument_group("optional arguments (SRT)")
        extra_srt_options.add_argument("--srt-keep-unknown-html-tags", action="store_true",
                                       help="(input) do not strip unrecognized HTML tags")
        extra_srt_options.add_argument("--srt-keep-html-tags", action="store_true",
                                       help="(input) do not convert HTML tags to SubStation internally,"
                                            " this implies --srt-keep-unknown-html-tags")
        extra_srt_options.add_argument("--srt-keep-ssa-tags", action="store_true",
                                       help="(output) do not convert/strip SubStation tags for output")

        extra_sub_options = parser.add_argument_group("optional arguments (MicroDVD)")
        extra_sub_options.add_argument("--sub-no-write-fps-declaration", action="store_true",
                                       help="(output) omit writing FPS as first zero-length subtitle")

    def __call__(self, argv: list[str]) -> int:
        try:
            return self.main(argv)
        except KeyboardInterrupt:
            print("\nAborted by user.", file=sys.stderr)
            return 1

    def main(self, argv: list[str]) -> int:
        args = self.parser.parse_args(argv)
        errors = 0

        if args.verbose:
            logging.basicConfig(level=logging.DEBUG)
        
        output_dir: Path | None = args.output_dir

        if output_dir is not None and not output_dir.exists():
            output_dir.mkdir(parents=True)

        if args.merge_report is not None and not args.merge:
            self.parser.error("--merge-report requires at least one --merge")

        if args.merge_strict and not args.merge:
            self.parser.error("--merge-strict requires at least one --merge")

        if args.merge and not args.files:
            self.parser.error("--merge requires an input file to use as the original reference")

        if args.merge and len(args.files) != 1:
            self.parser.error("--merge processes exactly one input file")

        if args.output_enc is None:
            args.output_enc = args.input_enc

        extra_input_args: dict[str, Any] = {}
        extra_output_args: dict[str, Any] = {}
        if args.srt_keep_unknown_html_tags:
            extra_input_args["keep_unknown_html_tags"] = True
        if args.srt_keep_html_tags:
            extra_input_args["keep_html_tags"] = True
        if args.srt_keep_ssa_tags:
            extra_output_args["keep_ssa_tags"] = True
        if args.sub_no_write_fps_declaration:
            extra_output_args["write_fps_declaration"] = False
        logger.debug("Extra arguments to SSAFile.from_file(): %r", extra_input_args)
        logger.debug("Extra arguments to SSAFile.to_file(): %r", extra_output_args)

        input_paths: list[Path] = args.files
        if input_paths:
            for inpath in input_paths:
                if not inpath.exists():
                    print(f"Skipping {inpath} (does not exist)")
                    errors += 1
                elif not inpath.is_file():
                    print(f"Skipping {inpath} (not a file)")
                    errors += 1
                else:
                    with inpath.open("r", encoding=args.input_enc, errors=args.enc_error_handling) as infile:
                        subs = SSAFile.from_file(infile, args.input_format, fps=args.fps, **extra_input_args)

                    merge_result = None
                    if args.merge:
                        try:
                            revisions = self.load_revisions(args, extra_input_args)
                            merge_result = subs.merge_revisions(revisions)
                        except (OSError, TypeError, ValueError) as exc:
                            print(f"Cannot merge {inpath}: {exc}", file=sys.stderr)
                            errors += 1
                            continue
                        subs = merge_result.subs

                    self.process(subs, args)

                    if args.output_format is None:
                        outpath = inpath
                        output_format = subs.format
                        assert output_format is not None, "subs.format must not be None (it was read from file)"
                    else:
                        ext = get_file_extension(args.output_format)
                        outpath = inpath.with_suffix(ext)
                        output_format = args.output_format
                        assert output_format is not None, "args.output_format must not be None (see if/else)"

                    if output_dir is not None:
                        filename = outpath.name
                        outpath = output_dir / filename

                    with outpath.open("w", encoding=args.output_enc, errors=args.enc_error_handling) as outfile:
                        subs.to_file(outfile, output_format, fps=args.fps, apply_styles=not args.clean,
                                     **extra_output_args)

                    if merge_result is not None and args.merge_report is not None:
                        self.write_merge_report(merge_result, args.merge_report)

                    if (
                        merge_result is not None
                        and args.merge_strict
                        and (merge_result.conflicts or merge_result.unresolved)
                    ):
                        print(
                            f"{inpath}: merge has {len(merge_result.conflicts)} conflict(s) and "
                            f"{len(merge_result.unresolved)} unresolved change(s); "
                            "see the merge report",
                            file=sys.stderr,
                        )
                        errors += 1
        elif not sys.stdin.isatty():
            infile = TextIOWrapper(sys.stdin.buffer, encoding=args.input_enc, errors=args.enc_error_handling)
            outfile = TextIOWrapper(sys.stdout.buffer, encoding=args.output_enc, errors=args.enc_error_handling)

            subs = SSAFile.from_file(infile, args.input_format, fps=args.fps)
            self.process(subs, args)
            output_format = args.output_format or subs.format
            assert output_format is not None, "output_format must not be None (it's either given or inferred at read time)"
            subs.to_file(outfile, output_format, fps=args.fps, apply_styles=not args.clean)
        else:
            self.parser.print_help()
            errors += 1

        return 0 if errors == 0 else 1

    @staticmethod
    def process(subs: SSAFile, args: argparse.Namespace) -> None:
        if args.shift is not None:
            subs.shift(ms=args.shift)
        elif args.shift_back is not None:
            subs.shift(ms=-args.shift_back)
        elif args.transform_framerate is not None:
            in_fps, out_fps = args.transform_framerate
            subs.transform_framerate(in_fps, out_fps)

        if args.clean:
            subs.remove_miscellaneous_events()

    @staticmethod
    def load_revisions(
            args: argparse.Namespace,
            extra_input_args: dict[str, Any],
    ) -> list[Any]:
        from .revision import Revision

        revisions: list[Revision] = []
        seen: set[str] = set()
        for author, path, version in args.merge:
            if author in seen:
                raise ValueError(f"Duplicate reviewer name: {author!r}")
            seen.add(author)
            if not path.is_file():
                raise FileNotFoundError(f"Revision for {author!r} not found: {path}")
            with path.open("r", encoding=args.input_enc, errors=args.enc_error_handling) as infile:
                revisions.append(Revision(
                    author=author,
                    subs=SSAFile.from_file(
                        infile,
                        args.input_format,
                        fps=args.fps,
                        **extra_input_args,
                    ),
                    version=version,
                ))
        return revisions

    @staticmethod
    def write_merge_report(result: Any, path: Path) -> None:
        import json

        with path.open("w", encoding="utf-8") as fp:
            json.dump(result.to_dict(), fp, ensure_ascii=False, indent=2)
            fp.write("\n")


def __main__() -> None:
    cli = Pysubs2CLI()
    rv = cli(sys.argv[1:])
    sys.exit(rv)


if __name__ == "__main__":
    __main__()
