#!/usr/bin/env python3
"""Generate and sign the 'Save to MoCi.shortcut' Apple Shortcut on macOS.

Creates a native binary `.shortcut` file configured for:
- iPhone & iPad Share Sheet (Text, URLs, Rich Text)
- iPhone Action Button / Back Tap (auto Clipboard fallback when no Share input)
- Mac Quick Actions / Services Menu & Menu Bar (syncs to iPhone via iCloud)

Flow (single-request fast path + sentence candidate picker):
1. Sends Shortcut Input (or Clipboard) to `POST /api/capture/text` as `context`.
2. If <= 6 CJK chars, backend saves immediately and returns `notificationText` -> Show Notification.
3. If > 6 CJK chars, backend strips boilerplate and returns `choiceLabels` -> Choose from List
   (supports multi-select + 'Type custom word…' fallback) -> saves each chosen word with cleaned context.

Usage:
    .venv/bin/python scripts/build_apple_shortcut.py \
        --url https://your-host.ts.net \
        --token YOUR_BEARER_TOKEN \
        --output "/tmp/Save to MoCi.shortcut" \
        --open
"""

from __future__ import annotations

import argparse
import os
import plistlib
import subprocess
import tempfile
import uuid
from pathlib import Path
from typing import Any

OBJ_CHAR = "\ufffc"


def _uid() -> str:
    return str(uuid.uuid4()).upper()


def _text_token(parts: list[str | dict[str, Any]]) -> dict[str, Any]:
    """Build a WFTextTokenString from literal strings and attachment dicts."""
    buf: list[str] = []
    attachments: dict[str, dict[str, Any]] = {}
    pos = 0
    for part in parts:
        if isinstance(part, str):
            buf.append(part)
            pos += len(part)
        else:
            attachments[f"{{{pos}, 1}}"] = part
            buf.append(OBJ_CHAR)
            pos += 1
    return {
        "Value": {
            "attachmentsByRange": attachments,
            "string": "".join(buf),
        },
        "WFSerializationType": "WFTextTokenString",
    }


def _plain_token(s: str) -> dict[str, Any]:
    return _text_token([s])


def _var_attachment(var_spec: dict[str, Any]) -> dict[str, Any]:
    return {
        "Value": var_spec,
        "WFSerializationType": "WFTextTokenAttachment",
    }


def _action_output(
    output_uuid: str,
    output_name: str,
    *,
    as_text: bool = False,
) -> dict[str, Any]:
    d: dict[str, Any] = {
        "Type": "ActionOutput",
        "OutputUUID": output_uuid,
        "OutputName": output_name,
    }
    if as_text:
        d["Aggrandizements"] = [
            {
                "Type": "WFCoercionVariableAggrandizement",
                "CoercionItemClass": "WFStringContentItem",
            }
        ]
    return d


def _named_var(name: str) -> dict[str, Any]:
    return {"Type": "Variable", "VariableName": name}


def _extension_input() -> dict[str, Any]:
    return {"Type": "ExtensionInput"}


def _repeat_item(*, as_text: bool = False) -> dict[str, Any]:
    d: dict[str, Any] = {"Type": "Variable", "VariableName": "Repeat Item"}
    if as_text:
        d["Aggrandizements"] = [
            {
                "Type": "WFCoercionVariableAggrandizement",
                "CoercionItemClass": "WFStringContentItem",
            }
        ]
    return d


def _dict_field(items: list[tuple[str, str | dict[str, Any]]]) -> dict[str, Any]:
    entries = []
    for k, v in items:
        val = _plain_token(v) if isinstance(v, str) else v
        entries.append(
            {
                "WFItemType": 0,  # Text
                "WFKey": _plain_token(k),
                "WFValue": val,
            }
        )
    return {
        "Value": {"WFDictionaryFieldValueItems": entries},
        "WFSerializationType": "WFDictionaryFieldValue",
    }


def build_shortcut_plist(base_url: str, api_token: str) -> dict[str, Any]:
    clean_url = base_url.strip().rstrip("/")
    clean_token = api_token.strip()

    u_url = _uid()
    u_tok = _uid()
    u_resp1 = _uid()
    u_notif1 = _uid()
    g_if1 = _uid()
    u_clean = _uid()
    u_title = _uid()
    u_labels = _uid()
    u_picked = _uid()
    g_rep1 = _uid()
    u_choice_txt = _uid()
    g_if2 = _uid()
    u_custom = _uid()
    u_split = _uid()
    u_first = _uid()
    u_resp2 = _uid()
    u_notif2 = _uid()

    capture_url_token = _text_token([_action_output(u_url, "MOCI_URL"), "/api/capture/text"])
    auth_header_token = _text_token(["Bearer ", _action_output(u_tok, "MOCI_TOKEN")])
    headers_field = _dict_field(
        [
            ("Authorization", auth_header_token),
            ("Content-Type", "application/json"),
        ]
    )

    actions: list[dict[str, Any]] = [
        # 1. Server URL
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.gettext",
            "WFWorkflowActionParameters": {
                "UUID": u_url,
                "CustomOutputName": "MOCI_URL",
                "WFTextActionText": clean_url,
            },
        },
        # 2. Bearer API Token
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.gettext",
            "WFWorkflowActionParameters": {
                "UUID": u_tok,
                "CustomOutputName": "MOCI_TOKEN",
                "WFTextActionText": clean_token,
            },
        },
        # 3. Initial POST /api/capture/text with Shortcut Input (auto-falls back to Clipboard)
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.downloadurl",
            "WFWorkflowActionParameters": {
                "UUID": u_resp1,
                "CustomOutputName": "CaptureResponse",
                "WFURL": capture_url_token,
                "WFHTTPMethod": "POST",
                "ShowHeaders": True,
                "WFHTTPHeaders": headers_field,
                "WFHTTPBodyType": "JSON",
                "WFJSONValues": _dict_field(
                    [
                        ("context", _text_token([_extension_input()])),
                        ("sourceType", "text"),
                        ("sourceTitle", "Apple Shortcut"),
                    ]
                ),
            },
        },
        # 4. Read notificationText (present when <= 6 CJK chars saved immediately)
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.getvalueforkey",
            "WFWorkflowActionParameters": {
                "UUID": u_notif1,
                "CustomOutputName": "DirectNotification",
                "WFInput": _var_attachment(_action_output(u_resp1, "CaptureResponse")),
                "WFDictionaryKey": "notificationText",
            },
        },
        # 5. If DirectNotification has any value -> Show Notification (fast path!)
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.conditional",
            "WFWorkflowActionParameters": {
                "GroupingIdentifier": g_if1,
                "WFControlFlowMode": 0,
                "WFCondition": 100,  # Has Any Value
                "WFInput": {
                    "Type": "Variable",
                    "Variable": _var_attachment(_action_output(u_notif1, "DirectNotification")),
                },
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.notification",
            "WFWorkflowActionParameters": {
                "WFNotificationActionTitle": "墨词 MoCi",
                "WFNotificationActionBody": _text_token(
                    [_action_output(u_notif1, "DirectNotification")]
                ),
            },
        },
        # 6. Otherwise -> Full sentence candidate picker
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.conditional",
            "WFWorkflowActionParameters": {
                "GroupingIdentifier": g_if1,
                "WFControlFlowMode": 1,
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.getvalueforkey",
            "WFWorkflowActionParameters": {
                "UUID": u_clean,
                "CustomOutputName": "CleanedContext",
                "WFInput": _var_attachment(_action_output(u_resp1, "CaptureResponse")),
                "WFDictionaryKey": "cleanedContext",
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.getvalueforkey",
            "WFWorkflowActionParameters": {
                "UUID": u_title,
                "CustomOutputName": "ExtractedTitle",
                "WFInput": _var_attachment(_action_output(u_resp1, "CaptureResponse")),
                "WFDictionaryKey": "extractedTitle",
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.getvalueforkey",
            "WFWorkflowActionParameters": {
                "UUID": u_labels,
                "CustomOutputName": "ChoiceLabels",
                "WFInput": _var_attachment(_action_output(u_resp1, "CaptureResponse")),
                "WFDictionaryKey": "choiceLabels",
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.choosefromlist",
            "WFWorkflowActionParameters": {
                "UUID": u_picked,
                "CustomOutputName": "PickedChoices",
                "WFInput": _var_attachment(_action_output(u_labels, "ChoiceLabels")),
                "WFChooseFromListActionPrompt": "Save which word(s) to MoCi?",
                "WFChooseFromListActionSelectMultiple": True,
            },
        },
        # Repeat with each chosen candidate
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.repeat.each",
            "WFWorkflowActionParameters": {
                "GroupingIdentifier": g_rep1,
                "WFControlFlowMode": 0,
                "WFInput": _var_attachment(_action_output(u_picked, "PickedChoices")),
            },
        },
        # Coerce Repeat Item explicitly to Text (WFStringContentItem) so `If ... is ...` is typed on iOS/macOS
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.gettext",
            "WFWorkflowActionParameters": {
                "UUID": u_choice_txt,
                "CustomOutputName": "ChoiceText",
                "WFTextActionText": _text_token([_repeat_item()]),
            },
        },
        # If ChoiceText (as Text) is "Type custom word…" -> Ask for Input, else split on space & take first item
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.conditional",
            "WFWorkflowActionParameters": {
                "GroupingIdentifier": g_if2,
                "WFControlFlowMode": 0,
                "WFCondition": 4,  # Is (exact string match)
                "WFConditionalActionString": "Type custom word…",
                "WFInput": {
                    "Type": "Variable",
                    "Variable": _var_attachment(
                        _action_output(u_choice_txt, "ChoiceText", as_text=True)
                    ),
                },
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.ask",
            "WFWorkflowActionParameters": {
                "UUID": u_custom,
                "WFAskActionPrompt": "Enter Chinese word to save:",
                "WFInputType": "Text",
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.setvariable",
            "WFWorkflowActionParameters": {
                "WFVariableName": "TargetWord",
                "WFInput": _var_attachment(_action_output(u_custom, "Provided Input")),
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.conditional",
            "WFWorkflowActionParameters": {
                "GroupingIdentifier": g_if2,
                "WFControlFlowMode": 1,
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.text.split",
            "WFWorkflowActionParameters": {
                "UUID": u_split,
                "text": _var_attachment(_action_output(u_choice_txt, "ChoiceText", as_text=True)),
                "WFTextSeparator": "Spaces",
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.getitemfromlist",
            "WFWorkflowActionParameters": {
                "UUID": u_first,
                "WFInput": _var_attachment(_action_output(u_split, "Split Text")),
                "WFItemSpecifier": "First Item",
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.setvariable",
            "WFWorkflowActionParameters": {
                "WFVariableName": "TargetWord",
                "WFInput": _var_attachment(_action_output(u_first, "Item from List")),
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.conditional",
            "WFWorkflowActionParameters": {
                "GroupingIdentifier": g_if2,
                "WFControlFlowMode": 2,
            },
        },
        # POST chosen word + cleaned sentence
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.downloadurl",
            "WFWorkflowActionParameters": {
                "UUID": u_resp2,
                "CustomOutputName": "SaveResponse",
                "WFURL": capture_url_token,
                "WFHTTPMethod": "POST",
                "ShowHeaders": True,
                "WFHTTPHeaders": headers_field,
                "WFHTTPBodyType": "JSON",
                "WFJSONValues": _dict_field(
                    [
                        ("word", _text_token([_named_var("TargetWord")])),
                        ("context", _text_token([_action_output(u_clean, "CleanedContext")])),
                        ("sourceTitle", _text_token([_action_output(u_title, "ExtractedTitle")])),
                        ("sourceType", "text"),
                    ]
                ),
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.getvalueforkey",
            "WFWorkflowActionParameters": {
                "UUID": u_notif2,
                "CustomOutputName": "SavedNotification",
                "WFInput": _var_attachment(_action_output(u_resp2, "SaveResponse")),
                "WFDictionaryKey": "notificationText",
            },
        },
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.notification",
            "WFWorkflowActionParameters": {
                "WFNotificationActionTitle": "墨词 MoCi",
                "WFNotificationActionBody": _text_token(
                    [_action_output(u_notif2, "SavedNotification")]
                ),
            },
        },
        # End Repeat
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.repeat.each",
            "WFWorkflowActionParameters": {
                "GroupingIdentifier": g_rep1,
                "WFControlFlowMode": 2,
            },
        },
        # End Outer If
        {
            "WFWorkflowActionIdentifier": "is.workflow.actions.conditional",
            "WFWorkflowActionParameters": {
                "GroupingIdentifier": g_if1,
                "WFControlFlowMode": 2,
            },
        },
    ]

    return {
        "WFWorkflowMinimumClientVersion": 900,
        "WFWorkflowMinimumClientVersionString": "900",
        "WFWorkflowClientVersion": "2302.0.4",
        "WFWorkflowIcon": {
            "WFWorkflowIconStartColor": 4282601983,  # Vermilion red
            "WFWorkflowIconGlyphNumber": 59771,      # Book glyph
        },
        "WFWorkflowTypes": ["ActionExtension", "QuickActions", "NCWidget", "MenuBar"],
        "WFWorkflowInputContentItemClasses": [
            "WFStringContentItem",
            "WFURLContentItem",
            "WFRichTextContentItem",
        ],
        "WFWorkflowHasShortcutInputVariables": True,
        "WFWorkflowNoInputBehavior": {
            "Name": "WFWorkflowNoInputBehaviorGetClipboard",
            "Parameters": {},
        },
        "WFWorkflowImportQuestions": [],
        "WFWorkflowActions": actions,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Build and sign Save to MoCi.shortcut on macOS")
    parser.add_argument("--url", required=True, help="MoCi base URL (e.g. https://host.ts.net)")
    parser.add_argument("--token", required=True, help="MoCi Bearer API token")
    parser.add_argument(
        "--output",
        default="/tmp/Save to MoCi.shortcut",
        help="Destination path for signed .shortcut file",
    )
    parser.add_argument(
        "--mode",
        choices=["people-who-know-me", "anyone"],
        default="people-who-know-me",
        help="macOS shortcuts sign mode",
    )
    parser.add_argument(
        "--open",
        action="store_true",
        help="Open the signed shortcut in macOS Shortcuts to import immediately",
    )
    args = parser.parse_args()

    out_path = Path(args.output).expanduser().resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)

    plist_data = build_shortcut_plist(args.url, args.token)

    with tempfile.NamedTemporaryFile(suffix=".shortcut", delete=False) as tmp:
        unsigned_path = Path(tmp.name)
        plistlib.dump(plist_data, tmp, fmt=plistlib.FMT_BINARY)

    try:
        subprocess.run(
            [
                "/usr/bin/shortcuts",
                "sign",
                "--mode",
                args.mode,
                "--input",
                str(unsigned_path),
                "--output",
                str(out_path),
            ],
            check=True,
        )
        print(f"Signed shortcut written to: {out_path}")
    finally:
        if unsigned_path.exists():
            os.unlink(unsigned_path)

    if args.open:
        subprocess.run(["/usr/bin/open", str(out_path)], check=True)
        print("Opened in macOS Shortcuts — click 'Add Shortcut' to install (syncs to iPhone via iCloud).")


if __name__ == "__main__":
    main()
