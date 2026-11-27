# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Make the step scripts importable by name, as they are when run from scripts/steps/."""

import os
import sys

_STEPS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "steps")
if _STEPS not in sys.path:
    sys.path.insert(0, _STEPS)
