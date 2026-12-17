"""Windows model manager. Only the shared, pinned catalog can name files."""

import asyncio
import hashlib
import os
import shutil
import stat
import sys
import threading

from .audio import local_speech as local


def model_name(data):
    spec = data.get("model")
    if not isinstance(spec, str) or not local.is_local(spec):
        raise ValueError("请选择本地语音模型")
    return spec


def linked(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def display_adapters():
    """Show the Windows adapters separately from ORT's execution providers."""
    if sys.platform != "win32":
        return []
    import win32api

    names = []
    index = 0
    while True:
        try:
            device = win32api.EnumDisplayDevices(None, index)
        except win32api.error:
            return names
        index += 1
        if device.DeviceString and device.DeviceString not in names:
            names.append(device.DeviceString)


def catalog():
    providers = []
    if local.python_supported() and local.runtime_available():
        try:
            import onnx_asr  # noqa: F401
            import onnxruntime

            providers = onnxruntime.get_available_providers()
        except (ImportError, OSError):
            pass
    models = []
    for spec, model in local.MODELS.items():
        folder = local.model_dir(spec)
        models.append(dict(spec=spec, size=sum(f[1] for f in model.files.values()),
                           installed=local.installed(spec), partial=any((folder / n).exists() for n in model.files),
                           languages=", ".join(model.languages)))
    return dict(type="catalog", models=models, ready="CPUExecutionProvider" in providers,
                cpu=os.cpu_count() or 1, adapters=display_adapters(), providers=providers, path=str(local.models_root()))


class Cancelled(Exception):
    pass


def change(op, spec, send, stop):
    previous = -1

    def progress(value):
        nonlocal previous
        if stop.is_set():
            raise Cancelled()
        # Reserve 100 for the successful hash check and final atomic rename.
        percent = min(99, int(value * 100))
        if percent > previous:
            send(dict(type="progress", percent=percent))
            previous = percent

    files = local.MODELS[spec].files
    folder = local.model_dir(spec)
    if linked(folder) or any(linked(folder / name) for name in files):
        raise ValueError("模型目录包含重定向，请先检查本地文件")
    total = sum(size for _, size, _ in files.values())
    progress(0)
    if op == "install":
        folder.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(folder).free < total:
            raise local.LocalSpeechError("模型安装暂存空间不足")
        local.install(spec, progress)
    elif op == "remove":
        for name in files:
            (folder / name).unlink(missing_ok=True)
        if folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()
    elif op == "verify":
        done = 0
        for name, (_, size, sha) in files.items():
            path = folder / name
            if not path.is_file() or path.stat().st_size != size:
                raise local.LocalSpeechError(f"缺少或不完整的文件 {name}")
            digest = hashlib.sha256()
            with path.open("rb") as source:
                while chunk := source.read(local.CHUNK):
                    digest.update(chunk)
                    done += len(chunk)
                    progress(done / total)
            if digest.hexdigest() != sha:
                raise local.LocalSpeechError(f"校验失败，请重新安装 {name}")
    else:
        raise ValueError("未知模型操作")
    send(dict(type="progress", percent=100))


async def manage(ui, data, stop):
    op = data["voice"]
    if op != "catalog":
        spec = model_name(data)
        cancel = threading.Event()
        task = asyncio.create_task(asyncio.to_thread(change, op, spec, ui.send, cancel))
        try:
            await asyncio.wait((task, stop), return_when=asyncio.FIRST_COMPLETED)
            if stop.done():
                cancel.set()
            await task
        except Cancelled:
            return 1
        finally:
            cancel.set()
    ui.send(await asyncio.to_thread(catalog))
    return 0
