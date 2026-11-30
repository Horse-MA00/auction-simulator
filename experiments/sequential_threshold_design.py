"""Shared design and output locations for the round-nine threshold study."""

from pathlib import Path

PROBABILITIES = (40, 50, 60, 70, 80)
BLOCKS = 5
OUTPUT = Path(__file__).resolve().parents[1] / "output"
STUDIES = {
    "v1": ("sequential-bid-v1", OUTPUT / "sequential-threshold-study"),
    "v2": ("sequential-bid-v2", OUTPUT / "sequential-threshold-study-v2"),
}


def parse_study_arguments(parser, directory_flag):
    parser.add_argument("--prompt-version", choices=STUDIES, default="v2")
    parser.add_argument(
        directory_flag, dest="directory", type=Path,
        help="Study directory (defaults to the selected prompt's directory)",
    )
    args = parser.parse_args()
    args.prompt_version, default_dir = STUDIES[args.prompt_version]
    args.directory = args.directory or default_dir
    return args
