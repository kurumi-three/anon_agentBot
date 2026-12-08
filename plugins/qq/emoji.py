"""Managed QQ emoji library. Only imported, decoded images may leave this store."""
from __future__ import annotations

import hashlib
import io
import json
import random
import re
import warnings
from pathlib import Path

from personai.common.storage import json_transaction, atomic_write_bytes
from personai.config import atomic_write_json, get_personai_dir
from personai.platform_adapter import files as fsio

EMOTIONS = {'happy': '开心', 'agree': '赞同', 'confused': '疑惑', 'sad': '难过',
            'comfort': '安慰', 'thanks': '感谢', 'surprised': '惊讶', 'neutral': '日常'}
MAX_IMPORT_BYTES = 8 * 1024 * 1024
MAX_ASSET_BYTES = 4 * 1024 * 1024
MAX_ITEMS = 200
_EXTENSIONS = {'image/png': '.png', 'image/jpeg': '.jpg', 'image/gif': '.gif'}
_ID = re.compile(r'[0-9a-f]{64}')


class EmojiConflict(ValueError):
    pass


def _root() -> Path:
    return get_personai_dir() / 'media' / 'emoji'


def _catalog() -> Path:
    return _root() / 'catalog.json'


def _read() -> list[dict]:
    try:
        data = json.loads(_catalog().read_text(encoding='utf-8'))
    except FileNotFoundError:
        return []
    except (OSError, ValueError):
        raise ValueError('表情索引无法读取，请恢复索引后重试。') from None
    if not isinstance(data, dict) or not isinstance(data.get('items'), list):
        raise ValueError('表情索引格式不正确。')
    return data['items']


def _revision(items: list[dict]) -> str:
    return hashlib.sha256(json.dumps(items, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _snapshot(items: list[dict]) -> dict:
    return {'items': [{**item, 'labelSource': label_source(item), 'description': item.get('description', '')} for item in items],
            'unclassifiedCount': sum(label_source(item) == 'unclassified' and item['enabled'] for item in items),
            'revision': _revision(items), 'emotions': EMOTIONS,
            'maxImportBytes': MAX_IMPORT_BYTES, 'maxItems': MAX_ITEMS}


def snapshot() -> dict:
    with json_transaction(_catalog()):
        return _snapshot(_read())


def _save(items: list[dict]) -> dict:
    atomic_write_json(_catalog(), {'schemaVersion': 1, 'items': items})
    return _snapshot(items)


def _asset_path(item: dict) -> Path:
    asset_id, media = item.get('id', ''), item.get('mediaType', '')
    if not isinstance(asset_id, str) or not _ID.fullmatch(asset_id) or media not in _EXTENSIONS:
        raise ValueError('表情引用无效。')
    root = (_root() / 'assets').resolve()
    path = root / (asset_id + _EXTENSIONS[media])
    if path.resolve().parent != root or path.is_symlink():
        raise ValueError('表情文件不在受管目录中。')
    return path


def _normalize(payload: bytes) -> tuple[bytes, str, int, int, int]:
    from PIL import Image, UnidentifiedImageError
    if not payload or len(payload) > MAX_IMPORT_BYTES:
        raise ValueError('请选择不超过 8 MB 的 PNG、JPG、GIF 或 WEBP 图片。')
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error', Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(payload)) as image:
                kind = image.format
                width, height = image.size
                frames = getattr(image, 'n_frames', 1)
                if kind not in ('PNG', 'JPEG', 'GIF', 'WEBP'):
                    raise ValueError('只支持 PNG、JPG、GIF 和 WEBP 图片。')
                if (max(width, height) > 4096 or width * height > 16_000_000
                        or frames > 120 or width * height * frames > 60_000_000):
                    raise ValueError('图片尺寸或动画帧数过大，请缩小后导入。')
                output = io.BytesIO()
                if kind == 'GIF' or (kind == 'WEBP' and frames > 1):
                    decoded, durations = [], []
                    for index in range(frames):
                        image.seek(index)
                        frame = image.convert('RGBA')
                        frame.info.clear()
                        decoded.append(frame)
                        durations.append(max(20, min(10000, int(image.info.get('duration', 100)))))
                    decoded[0].save(output, format='GIF', save_all=True,
                                    append_images=decoded[1:], duration=durations,
                                    loop=0, disposal=2)
                    media = 'image/gif'
                else:
                    clean = image.convert('RGB' if kind == 'JPEG' else 'RGBA')
                    clean.info.clear()
                    clean.save(output, format='JPEG' if kind == 'JPEG' else 'PNG')
                    media = 'image/jpeg' if kind == 'JPEG' else 'image/png'
                data = output.getvalue()
                if len(data) > MAX_ASSET_BYTES:
                    raise ValueError('处理后的图片超过 4 MB，请缩小后导入。')
                return data, media, width, height, frames
    except (UnidentifiedImageError, OSError, EOFError, Image.DecompressionBombError,
            Image.DecompressionBombWarning):
        raise ValueError('图片损坏或格式不受支持。') from None


def save_labeled_image(
    payload: bytes,
    *,
    name: str,
    emotions: list[str],
    tags: list[str],
    description: str,
    source: str = 'auto',
) -> dict:
    """Import an image and immediately label it so search_emojis/send_emoji can use it."""
    clean_name = re.split(r'[/\\]', str(name or ''))[-1].strip()[:80]
    clean_emotions = list(dict.fromkeys(str(e or '').strip() for e in (emotions or []) if str(e or '').strip()))
    clean_tags = list(dict.fromkeys(str(t or '').strip() for t in (tags or []) if str(t or '').strip()))
    clean_desc = str(description or '').strip()
    if (not clean_name or not 1 <= len(clean_emotions) <= 3
            or any(v not in EMOTIONS for v in clean_emotions)
            or not 1 <= len(clean_tags) <= 8 or any(len(t) > 30 for t in clean_tags)
            or not clean_desc or len(clean_desc) > 160):
        raise ValueError('请填写名称、1–3 个有效情绪、1–8 个标签（每个不超过 30 字）和不超过 160 字的描述。')
    label_kind = 'manual' if source == 'manual' else 'auto'

    data, media, width, height, frames = _normalize(payload)
    digest = hashlib.sha256(data).hexdigest()
    with json_transaction(_catalog()):
        items = _read()
        existing = next((item for item in items if item['id'] == digest), None)
        if existing is not None:
            atomic_write_bytes(_asset_path(existing), data)
            if label_source(existing) == 'unclassified' or label_kind == 'manual':
                existing.update(
                    name=clean_name,
                    emotions=clean_emotions,
                    tags=clean_tags,
                    description=clean_desc,
                    enabled=True,
                    labelSource=label_kind,
                )
                _save(items)
            return {
                'id': digest,
                'duplicate': True,
                'name': existing['name'],
                'emotions': list(existing['emotions']),
                'tags': list(existing['tags']),
                'description': existing.get('description', ''),
            }
        if len(items) >= MAX_ITEMS:
            raise ValueError('表情库最多保存 200 张，请先移除不用的表情。')
        item = {
            'id': digest,
            'name': clean_name,
            'mediaType': media,
            'bytes': len(data),
            'width': width,
            'height': height,
            'frames': frames,
            'emotions': clean_emotions,
            'tags': clean_tags,
            'enabled': True,
            'description': clean_desc,
            'labelSource': label_kind,
        }
        path = _asset_path(item)
        fsio.make_parents(path)
        atomic_write_bytes(path, data)
        items.append(item)
        _save(items)
        return {
            'id': digest,
            'duplicate': False,
            'name': clean_name,
            'emotions': clean_emotions,
            'tags': clean_tags,
            'description': clean_desc,
        }


def import_image(payload: bytes, name: str = '') -> dict:
    data, media, width, height, frames = _normalize(payload)
    digest = hashlib.sha256(data).hexdigest()
    with json_transaction(_catalog()):
        items = _read()
        existing = next((item for item in items if item['id'] == digest), None)
        if existing:
            atomic_write_bytes(_asset_path(existing), data)
            return {**_snapshot(items), 'importedId': digest, 'duplicate': True}
        if len(items) >= MAX_ITEMS:
            raise ValueError('表情库最多保存 200 张，请先移除不用的表情。')
        title = re.split(r'[/\\]', name)[-1].strip()[:80] or '未命名表情'
        item = {'id': digest, 'name': title, 'mediaType': media, 'bytes': len(data),
                'width': width, 'height': height, 'frames': frames, 'emotions': ['neutral'],
                'tags': [], 'enabled': True, 'description': '', 'labelSource': 'unclassified'}
        path = _asset_path(item)
        fsio.make_parents(path)
        # Serialised immutable writes: readers use this same catalog lock.
        atomic_write_bytes(path, data)
        items.append(item)
        return {**_save(items), 'importedId': digest, 'duplicate': False}


def update(asset_id: str, expected: str, *, name: str, emotions: list[str], tags: list[str], enabled: bool, description: str | None = None) -> dict:
    if description is not None and (not isinstance(description, str) or len(description) > 160):
        raise ValueError('表情描述最多 160 字。')
    if (not name.strip() or len(name) > 80 or not emotions or len(emotions) > len(EMOTIONS)
            or any(value not in EMOTIONS for value in emotions) or len(tags) > 12
            or any(not tag.strip() or len(tag) > 30 for tag in tags)):
        raise ValueError('请填写名称，选择情绪；最多 12 个标签，每个不超过 30 字。')
    with json_transaction(_catalog()):
        items = _read()
        if _revision(items) != expected:
            raise EmojiConflict('表情库已变化，请刷新后再保存。')
        item = next((item for item in items if item['id'] == asset_id), None)
        if item is None:
            raise ValueError('表情已移除。')
        item.update(name=name.strip(), emotions=list(dict.fromkeys(emotions)),
                    tags=list(dict.fromkeys(tag.strip() for tag in tags)), enabled=enabled, labelSource='manual')
        if description is not None:
            item['description'] = description.strip()
        return _save(items)


def remove(asset_id: str, expected: str) -> dict:
    with json_transaction(_catalog()):
        items = _read()
        if _revision(items) != expected:
            raise EmojiConflict('表情库已变化，请刷新后再删除。')
        item = next((item for item in items if item['id'] == asset_id), None)
        if item is None:
            raise ValueError('表情已移除。')
        path = _asset_path(item)
        result = _save([other for other in items if other['id'] != asset_id])
        fsio.remove_file(path)
        return result


def read_image(asset_id: str, *, require_enabled: bool = False) -> tuple[bytes, str]:
    with json_transaction(_catalog()):
        item = next((item for item in _read() if item['id'] == asset_id), None)
        if item is None or (require_enabled and not item['enabled']):
            raise ValueError('表情已删除或停用。')
        path = _asset_path(item)
        try:
            with path.open('rb') as file:
                data = file.read(MAX_ASSET_BYTES + 1)
        except OSError:
            raise ValueError('表情文件丢失，请重新导入。') from None
        if len(data) > MAX_ASSET_BYTES or hashlib.sha256(data).hexdigest() != asset_id:
            raise ValueError('表情文件已改变，请重新导入。')
        return data, item['mediaType']


def preview(asset_id: str) -> bytes:
    from PIL import Image
    data, _ = read_image(asset_id)
    with Image.open(io.BytesIO(data)) as image:
        image.seek(0)
        thumb = image.convert('RGBA')
        thumb.thumbnail((192, 192))
        output = io.BytesIO()
        thumb.save(output, format='PNG')
        return output.getvalue()


def choose(emotion: str, keyword: str = '', *, recent: tuple[str, ...] = ()) -> str:
    if emotion not in EMOTIONS or not isinstance(keyword, str) or len(keyword) > 60:
        raise ValueError('表情情绪或关键词不正确。')
    needle = keyword.strip().casefold()
    with json_transaction(_catalog()):
        items = [item for item in _read() if item['enabled'] and emotion in item['emotions']]
        if needle:
            items = [item for item in items if needle in (' '.join(item['tags']) + ' ' + item['name'] + ' ' + item.get('description', '')).casefold()]
        if not items:
            raise ValueError(f'没有匹配且已启用的“{EMOTIONS[emotion]}”表情' + ('（关键词也必须匹配名称、描述或标签）' if needle else '') + '。请在表情库检查分类和启用状态，本轮用文字说明原因。')
        fresh = [item for item in items if item['id'] not in recent]
        return random.SystemRandom().choice(fresh or items)['id']


def search(query: str, *, recent: tuple[str, ...] = ()) -> list[dict]:
    """Return bounded, labeled candidates without reading or sending images."""
    from .emoji_search import MAX_CANDIDATES, rank
    with json_transaction(_catalog()):
        items = []
        for item in _read():
            if not item['enabled'] or label_source(item) == 'unclassified':
                continue
            try:
                if not _asset_path(item).is_file():
                    continue
            except ValueError:
                continue
            items.append(item)
        return [{key: item.get(key, '') for key in ('id', 'name', 'emotions', 'tags', 'description')}
                | {'revision': _revision([item]), 'recent': item['id'] in recent}
                for item in rank(items, query, recent=recent)[:MAX_CANDIDATES]]


def resolve_candidate(asset_id: str, revision: str) -> str:
    """Recheck the exact metadata snapshot offered during this tool turn."""
    if not isinstance(asset_id, str) or not _ID.fullmatch(asset_id):
        raise ValueError('表情候选 ID 无效。')
    with json_transaction(_catalog()):
        item = next((item for item in _read() if item['id'] == asset_id), None)
        if not item or not item['enabled'] or _revision([item]) != revision:
            raise ValueError('表情候选已修改、停用或删除，本轮请用文字回答。')
    return asset_id


def label_source(item: dict) -> str:
    """Infer old untouched imports without discarding existing manual tags."""
    if item.get('labelSource') in ('manual', 'auto', 'unclassified'):
        return item['labelSource']
    return 'manual' if item.get('tags') or item.get('emotions') != ['neutral'] else 'unclassified'


def classification_candidates() -> list[dict]:
    with json_transaction(_catalog()):
        return [{'id': item['id'], 'revision': _revision([item])} for item in _read()
                if item['enabled'] and label_source(item) == 'unclassified']


def apply_classification(asset_id: str, expected: str, labels: dict) -> bool:
    emotions, tags, description = labels['emotions'], labels['tags'], labels['description']
    if (not isinstance(emotions, list) or not 1 <= len(emotions) <= 3
            or any(not isinstance(v, str) or v not in EMOTIONS for v in emotions)
            or not isinstance(tags, list) or len(tags) > 8
            or any(not isinstance(v, str) or not v.strip() or len(v) > 30 for v in tags)
            or not isinstance(description, str) or not description.strip() or len(description) > 160):
        raise ValueError('模型返回的表情分类格式不正确。')
    with json_transaction(_catalog()):
        items = _read()
        item = next((item for item in items if item['id'] == asset_id), None)
        if (not item or not item['enabled'] or _revision([item]) != expected
                or label_source(item) != 'unclassified'):
            return False  # A user edit, deletion or concurrent classification wins.
        item.update(emotions=list(dict.fromkeys(emotions)),
                    tags=list(dict.fromkeys(v.strip() for v in tags)),
                    description=description.strip(), labelSource='auto')
        _save(items)
        return True


def classification_image(asset_id: str) -> bytes:
    """Small JPEG; sample three GIF frames without changing the original asset."""
    from PIL import Image, ImageDraw
    data, _ = read_image(asset_id, require_enabled=True)
    with Image.open(io.BytesIO(data)) as image:
        count = getattr(image, 'n_frames', 1)
        indices = sorted({0, count // 2, count - 1}) if count > 1 else [0]
        size = 256 if count > 1 else 512
        sheet = Image.new('RGB', (size * len(indices), size + (20 if count > 1 else 0)), 'white')
        for column, index in enumerate(indices):
            image.seek(index)
            frame = image.convert('RGBA')
            frame.thumbnail((size, size))
            sheet.paste(frame, (column * size + (size - frame.width) // 2, (size - frame.height) // 2), frame)
            if count > 1:
                ImageDraw.Draw(sheet).text((column * size + 5, size + 3), f'Frame {index + 1}', fill='black')
        output = io.BytesIO()
        sheet.save(output, format='JPEG', quality=85)
        return output.getvalue()
