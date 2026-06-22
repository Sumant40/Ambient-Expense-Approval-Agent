# ruff: noqa
# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.


from google.adk import Workflow
from .nodes import (
    parse_event, check_threshold, auto_approve,
    security_check, risk_reviewer, attach_alert,
    request_human_decision, apply_human_decision, record_decision,
)

root_agent = Workflow(
    name="expense_approval_workflow",
    edges=[
        ("START", parse_event, check_threshold),
        (check_threshold, {
            "auto": auto_approve,
            "review": security_check,
        }),
        (auto_approve, record_decision),
        (security_check, {
            "clean": risk_reviewer,
            "security_flag": request_human_decision,
        }),
        (risk_reviewer, attach_alert, request_human_decision),
        (request_human_decision, apply_human_decision, record_decision),
    ],
)