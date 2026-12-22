"""Static OHPM inventory; never install, resolve registries or execute package scripts."""
from pathlib import Path
import re
from collections import deque

from .portal_application import _read

PACKAGE = re.compile(r'^(?:@[A-Za-z0-9_.-]+/)?[A-Za-z0-9_][A-Za-z0-9_.-]*$')


def inspect_dependencies(source: Path, application: dict) -> dict:
    root = Path(source).resolve()
    items, issues = [], []
    def issue(code, severity, path, message):
        issues.append(dict(code=code, severity=severity, path=str(path), message=message))
    modules = deque([root, root / application['moduleDir']])
    profile = root / 'build-profile.json5'
    if profile.is_file():
        try:
            declared = _read(profile).get('modules')
            if not isinstance(declared, list): raise ValueError('构建模块声明必须是列表')
            for module in declared:
                if not isinstance(module, dict) or not isinstance(module.get('srcPath'), str) or not module['srcPath'].strip():
                    raise ValueError('构建模块路径无效')
                modules.append(root / module['srcPath'])
        except (ValueError, OSError, TypeError, KeyError) as error:
            issue('invalid_dependency','error','build-profile.json5',str(error))
    visited, scanned = set(), []
    while modules:
        folder = modules.popleft()
        manifest = folder / 'oh-package.json5'
        try:
            if not folder.resolve().is_relative_to(root): raise ValueError('依赖模块超出工程目录')
            for part in [manifest, *manifest.parents]:
                if part == root: break
                if part.is_symlink() or (part.exists() and bool(getattr(part.stat(follow_symlinks=False),'st_file_attributes',0)&0x400)):
                    raise ValueError('依赖清单不能经过链接或重解析点')
            if folder.resolve() in visited: continue
            visited.add(folder.resolve())
            folder = folder.resolve()
            manifest = folder / 'oh-package.json5'
            if not manifest.is_file(): continue
            resolved = manifest.resolve()
            if not resolved.is_relative_to(root): raise ValueError('依赖清单超出工程目录')
            scanned.append(manifest.relative_to(root).as_posix())
            data = _read(manifest)
            for section in ('dependencies','devDependencies','dynamicDependencies'):
                entries = data.get(section, {})
                if not isinstance(entries, dict): raise ValueError(section+' 必须是对象')
                for name, version in entries.items():
                    if (not PACKAGE.fullmatch(name) or not isinstance(version, str) or not version.strip()
                            or len(version) > 2048 or any(ord(c)<32 for c in version)):
                        raise ValueError('依赖名称或版本格式无效')
                    item = dict(manifest=manifest.relative_to(root).as_posix(), section=section,
                                name=name, version=version, resolution='unverified')
                    if version.startswith('file:'):
                        candidate = folder / version[5:]
                        target = candidate.resolve()
                        if not target.is_relative_to(root):
                            raise ValueError('本地依赖逃出上传工程：'+name)
                        for part in [candidate, *candidate.parents]:
                            if part == root: break
                            if part.is_symlink() or (part.exists() and bool(getattr(part.stat(follow_symlinks=False),'st_file_attributes',0)&0x400)):
                                raise ValueError('本地依赖不能经过链接或重解析点')
                        if not target.exists(): raise ValueError('本地依赖缺失：'+name)
                        if target.is_dir() and not (target/'oh-package.json5').is_file():
                            raise ValueError('本地依赖目录缺少oh-package.json5：'+name)
                        item.update(resolution='local_present', localPath=target.relative_to(root).as_posix())
                        if target.is_dir(): modules.append(candidate)
                    else:
                        issue('dependency_unverified','warning',manifest.relative_to(root),
                              f'{name} {version} 尚未核实注册表、网络或缓存可用性；构建前需实际解析依赖。')
                    items.append(item)
        except (ValueError, OSError, TypeError, KeyError) as error:
            issue('invalid_dependency','error',str(manifest),str(error))
    return dict(items=items, issues=issues, scannedManifests=scanned, buildVerified=False, installationPerformed=False,
                scope='只核对声明和本地路径；未访问注册表，不代表全部依赖已安装或能够构建。')
