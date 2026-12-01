#!/bin/bash
# Oracle solution: apply the reference implementation of scoped signature approvals.
set -euo pipefail
cd /app
git apply --whitespace=nowarn /solution/solution.patch
echo "Scoped signature approvals applied."