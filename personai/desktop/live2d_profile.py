"""Model profile: what one Live2D model can do, read from its own files.

The pet speaks in intents (emotion words, head angles, mouth). This module
maps them onto whatever a model actually ships, so a new model needs no code:

- motion groups present in model3.json;
- expressions (exp3) matched by name, or toggle parameters (0..1 switches
  that riggers expose instead of expressions) matched by display name;
- head/body angles. Some rigs drive ParamAngle* from physics; writing those
  directly fights the simulation, so the profile targets the physics input
  that feeds them instead.

Pure file parsing, no Qt or Live2D runtime. A user override file in the model
folder replaces individual guesses.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import re
from typing import Optional

from personai.common.log import get_logger

_log = get_logger("live2d_profile")

OVERRIDE_FILE = "personai-profile.json"

# Cubism standard angle channels and the full deflection the pet uses for them.
ANGLE_CHANNELS = ("ParamAngleX", "ParamAngleY", "ParamAngleZ",
                  "ParamBodyAngleX", "ParamBodyAngleY", "ParamBodyAngleZ")
EYE_CHANNELS = ("ParamEyeBallX", "ParamEyeBallY")
MOUTH_CHANNEL = "ParamMouthOpenY"

# Display-name keywords per emotion, most specific first. Shared by exp3 names
# and toggle parameters; a model may name the same face either way. Exact
# combination names come first so models that ship them keep their best face.
EMOTION_KEYWORDS: dict[str, tuple[str, ...]] = {
    "开心": ("笑", "星星眼", "开心", "高兴", "smile", "happy"),
    "生气": ("组合1 生气", "生气", "黑脸", "怒", "angry"),
    "喜欢": ("组合2 爱心", "爱心", "喜欢", "love", "heart"),
    "害羞": ("脸红", "害羞", "红晕", "blush", "shy"),
    "难过": ("哭", "泪", "难过", "sad", "cry", "tear"),
    "惊讶": ("颤抖嘴", "惊", "圈圈眼", "晕晕", "surprise"),
    "无奈": ("流汗", "冷汗", "扶脸", "无奈", "sweat"),
    "得意": ("比耶", "得意", "前倾", "proud"),
    "疲惫": ("黑眼圈", "屑屑眼", "累", "困", "tired"),
    "调皮": ("吐舌", "> <", "><", "调皮", "tongue"),
    "平静": (),
}

_STANDARD_PREFIXES = ("ParamAngle", "ParamBody", "ParamEye", "ParamBrow", "ParamMouth", "ParamBreath",
                      "ParamHair", "ParamArm", "ParamHand", "ParamShoulder")

# Expressions that hide built-in watermarks; applied for the whole session.
WATERMARK_EXPRESSIONS = ("关闭水印", "水印开关")


@dataclass
class ModelProfile:
    path: str = ""
    motion_groups: tuple[str, ...] = ()
    expressions: tuple[str, ...] = ()
    # emotion -> ("expression", name) | ("params", {param: value})
    emotions: dict[str, tuple[str, object]] = field(default_factory=dict)
    # Standard channel -> parameter actually written (itself or its physics input).
    channels: dict[str, str] = field(default_factory=dict)
    part_names: dict[str, str] = field(default_factory=dict)
    persistent_expressions: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()

    def channel(self, standard: str) -> Optional[str]:
        return self.channels.get(standard)

    def emotion(self, emotion: str):
        return self.emotions.get(emotion)

    def summary(self) -> dict:
        """JSON-safe description for diagnostics and the admin page."""
        return {
            "motionGroups": list(self.motion_groups),
            "expressions": list(self.expressions),
            "emotions": {key: {"kind": kind, "target": target}
                         for key, (kind, target) in self.emotions.items()},
            "channels": dict(self.channels),
            "notes": list(self.notes),
        }


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001 - missing or broken side files only reduce capability
        return {}


def _first(keywords: tuple[str, ...], candidates: list[str], labels: dict[str, str] | None = None) -> Optional[str]:
    """Earliest keyword wins, so exact known names outrank loose matches."""
    for keyword in keywords:
        for candidate in candidates:
            if keyword.lower() in (labels or {}).get(candidate, candidate).lower():
                return candidate
    return None


def _toggle_name(name: str) -> str:
    """Strip numbering such as "7. 脸红" used by key-style rigs."""
    return re.sub(r"^\s*\d+\s*[.、:：]\s*", "", name or "").strip()


def _physics_inputs(physics: dict) -> dict[str, str]:
    """Standard angle output -> the single physics input that drives it.

    Only single-input settings qualify: then the input alone decides the head
    angle and writing it moves the head the way a face tracker would. The
    output is roughly proportional (a ±30 input gave ±28 on a tested rig).
    """
    result: dict[str, str] = {}
    for setting in physics.get("PhysicsSettings") or []:
        inputs = setting.get("Input") or []
        if len(inputs) != 1:
            continue
        source = (inputs[0].get("Source") or {}).get("Id")
        for output in setting.get("Output") or []:
            target = (output.get("Destination") or {}).get("Id")
            if target in ANGLE_CHANNELS and isinstance(source, str) and source != target:
                result[target] = source
    return result


def _physics_outputs(physics: dict) -> set[str]:
    return {(o.get("Destination") or {}).get("Id")
            for s in physics.get("PhysicsSettings") or [] for o in s.get("Output") or []}


def build_profile(model_path: str | Path) -> ModelProfile:
    path = Path(model_path)
    model = _read_json(path)
    refs = model.get("FileReferences") if isinstance(model.get("FileReferences"), dict) else {}
    profile = ModelProfile(path=str(path))
    notes: list[str] = []

    motions = refs.get("Motions")
    profile.motion_groups = tuple(motions) if isinstance(motions, dict) else ()
    expressions = [e.get("Name") for e in refs.get("Expressions") or []
                   if isinstance(e, dict) and isinstance(e.get("Name"), str)]
    profile.expressions = tuple(expressions)
    profile.persistent_expressions = tuple(n for n in WATERMARK_EXPRESSIONS if n in expressions)

    display = _read_json(path.parent / refs["DisplayInfo"]) if isinstance(refs.get("DisplayInfo"), str) else {}
    param_names = {p.get("Id"): p.get("Name") or "" for p in display.get("Parameters") or [] if isinstance(p, dict)}
    profile.part_names = {p.get("Id"): p.get("Name") or "" for p in display.get("Parts") or [] if isinstance(p, dict)}
    physics = _read_json(path.parent / refs["Physics"]) if isinstance(refs.get("Physics"), str) else {}

    # Without cdi3 the parameter list is unknown; assume the Cubism standard set.
    known = set(param_names) or set(ANGLE_CHANNELS + EYE_CHANNELS + (MOUTH_CHANNEL,))
    driven = _physics_outputs(physics)
    inputs = _physics_inputs(physics)
    for channel in ANGLE_CHANNELS + EYE_CHANNELS + (MOUTH_CHANNEL,):
        if channel not in known:
            continue
        if channel in driven:
            source = inputs.get(channel)
            if source and source in known:
                profile.channels[channel] = source
                notes.append(f"{channel} 由物理驱动，改写输入 {source}")
            else:
                notes.append(f"{channel} 由物理驱动且无单一输入，跳过")
            continue
        profile.channels[channel] = channel

    # Toggle candidates: named, not simulated, not a standard face/pose channel
    # (e.g. "左眼 微笑" must not become "开心"). The pet keeps only 0..1 switches
    # after reading real ranges from the loaded model.
    feeds = {(i.get("Source") or {}).get("Id")
             for s in physics.get("PhysicsSettings") or [] for i in s.get("Input") or []}
    # Unlabeled parameters (display name == id) are rig internals, not switches.
    toggles = {pid: _toggle_name(name) for pid, name in param_names.items()
               if pid not in driven and pid not in feeds and _toggle_name(name)
               and _toggle_name(name) != pid and not pid.startswith(_STANDARD_PREFIXES)}
    for emotion, keywords in EMOTION_KEYWORDS.items():
        expression = _first(keywords, expressions)
        if expression:
            profile.emotions[emotion] = ("expression", expression)
            continue
        toggle = _first(keywords, list(toggles), labels=toggles)
        if toggle:
            profile.emotions[emotion] = ("params", {toggle: 1.0})

    _apply_override(profile, path.parent / OVERRIDE_FILE, notes)
    profile.notes = tuple(notes)
    return profile


def _apply_override(profile: ModelProfile, file: Path, notes: list[str]) -> None:
    """User corrections win over guesses. Unknown targets are dropped, not trusted."""
    data = _read_json(file)
    emotions = data.get("emotions")
    if not isinstance(emotions, dict):
        return
    for emotion, target in emotions.items():
        if emotion not in EMOTION_KEYWORDS:
            continue
        if target is None:
            profile.emotions.pop(emotion, None)
        elif isinstance(target, str) and target in profile.expressions:
            profile.emotions[emotion] = ("expression", target)
        elif isinstance(target, dict) and target and all(
                isinstance(k, str) and isinstance(v, (int, float)) for k, v in target.items()):
            profile.emotions[emotion] = ("params", {k: float(v) for k, v in target.items()})
        else:
            notes.append(f"忽略无效的情绪配置：{emotion}")
