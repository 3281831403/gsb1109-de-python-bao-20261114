"""供不使用 ``python -m`` 的调用方运行 livecue 端到端取证的薄入口。

在仓库根目录执行：
    python3 tools/run_livecue_proof.py --workdir artifacts/livecue-proof
"""

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from livecue.proof import main

if __name__ == "__main__":
    raise SystemExit(main())
