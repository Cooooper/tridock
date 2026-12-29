#!/usr/bin/env python3
"""Resolve the supported subset of PBX and xcconfig device settings.

This is not an Xcode evaluator. A successful parse does not run script phases,
verify the Pod sandbox, compile sources, or validate a resulting application.
"""

import json
import os
import re
import fnmatch
import shlex
from pathlib import Path


# ---------------------------------------------------------------------------
# Minimal, spec-compliant OpenStep (NextStep) plist parser for project.pbxproj
# ---------------------------------------------------------------------------

class _OpenStepParser:
    def __init__(self, text):
        self.text = text
        self.n = len(text)
        self.pos = 0

    def _skip_ws_and_comments(self):
        t = self.text
        n = self.n
        while self.pos < n:
            ch = t[self.pos]
            if ch in ' \t\r\n':
                self.pos += 1
            elif ch == '/' and self.pos + 1 < n:
                nxt = t[self.pos + 1]
                if nxt == '/':
                    nl = t.find('\n', self.pos + 2)
                    self.pos = n if nl == -1 else nl + 1
                elif nxt == '*':
                    end = t.find('*/', self.pos + 2)
                    if end == -1:
                        raise ValueError('Unterminated block comment in pbxproj')
                    self.pos = end + 2
                else:
                    break
            else:
                break

    def parse(self):
        self._skip_ws_and_comments()
        val = self._parse_value()
        return val

    def _parse_value(self):
        self._skip_ws_and_comments()
        if self.pos >= self.n:
            raise ValueError('Unexpected EOF in pbxproj')
        ch = self.text[self.pos]
        if ch == '{':
            return self._parse_dict()
        if ch == '(':
            return self._parse_array()
        if ch == '"':
            return self._parse_quoted()
        if ch == '<':
            return self._parse_data()
        return self._parse_bare()

    def _parse_dict(self):
        self.pos += 1  # '{'
        out = {}
        while True:
            self._skip_ws_and_comments()
            if self.pos >= self.n:
                raise ValueError('Unterminated dict in pbxproj')
            if self.text[self.pos] == '}':
                self.pos += 1
                return out
            key = self._parse_value()
            self._skip_ws_and_comments()
            if self.pos >= self.n or self.text[self.pos] != '=':
                raise ValueError(f'Expected "=" after key {key!r} at pos {self.pos}')
            self.pos += 1
            val = self._parse_value()
            self._skip_ws_and_comments()
            if self.pos < self.n and self.text[self.pos] == ';':
                self.pos += 1
            out[key] = val

    def _parse_array(self):
        self.pos += 1  # '('
        out = []
        while True:
            self._skip_ws_and_comments()
            if self.pos >= self.n:
                raise ValueError('Unterminated array in pbxproj')
            if self.text[self.pos] == ')':
                self.pos += 1
                return out
            out.append(self._parse_value())
            self._skip_ws_and_comments()
            if self.pos < self.n and self.text[self.pos] == ',':
                self.pos += 1

    def _parse_quoted(self):
        self.pos += 1  # '"'
        buf = []
        t = self.text
        n = self.n
        while self.pos < n:
            ch = t[self.pos]
            if ch == '\\' and self.pos + 1 < n:
                nxt = t[self.pos + 1]
                self.pos += 2
                if nxt == 'n':
                    buf.append('\n')
                elif nxt == 'r':
                    buf.append('\r')
                elif nxt == 't':
                    buf.append('\t')
                else:
                    buf.append(nxt)
            elif ch == '"':
                self.pos += 1
                return ''.join(buf)
            else:
                buf.append(ch)
                self.pos += 1
        raise ValueError('Unterminated quoted string in pbxproj')

    def _parse_data(self):
        end = self.text.find('>', self.pos + 1)
        if end == -1:
            raise ValueError('Unterminated data literal in pbxproj')
        raw = self.text[self.pos + 1:end]
        self.pos = end + 1
        return raw.strip()

    def _parse_bare(self):
        start = self.pos
        t = self.text
        n = self.n
        while self.pos < n and t[self.pos] not in ' \t\r\n;,=(){}"':
            if t[self.pos] == '/' and self.pos + 1 < n and t[self.pos + 1] in '/*':
                break
            self.pos += 1
        if self.pos == start:
            raise ValueError(f'Unexpected token {t[self.pos]!r} at pos {self.pos}')
        return t[start:self.pos]


def parse_pbxproj(pbxproj_path):
    text = Path(pbxproj_path).read_text(encoding='utf-8', errors='replace')
    return _OpenStepParser(text).parse()


# ---------------------------------------------------------------------------
# .xcconfig parser (with #include + $(inherited) support)
# ---------------------------------------------------------------------------

def _split_xcconfig_tokens(val):
    if isinstance(val, list):
        out = []
        for item in val:
            out.extend(_split_xcconfig_tokens(item))
        return out
    s = str(val or '').strip()
    if not s:
        return []
    try:
        return shlex.split(s)
    except ValueError:
        return s.split()


def _condition(key, configuration, sdk_name):
    actual = {'sdk': sdk_name, 'arch': 'arm64', 'config': configuration, 'variant': 'normal'}
    for name, pattern in re.findall(r'\[([^=]+)=([^\]]+)\]', key):
        if name not in actual:
            raise ValueError('Unsupported Xcode setting condition: ' + key)
        if not fnmatch.fnmatchcase(actual[name], pattern):
            return None
    return key.split('[', 1)[0].strip()


def parse_build_settings_override(raw):
    """Parse user/CI Xcode build setting overrides (dict, KEY=VAL list, or ';'-delimited string).

    Examples:
      - {"ASSETCATALOG_COMPILER_APPICON_NAME": "AppIconDev"}
      - ["GCC_PREPROCESSOR_DEFINITIONS=$(inherited) NDEBUG=1 DEBUG=1"]
      - "ASSETCATALOG_COMPILER_APPICON_NAME=AppIconDev;GCC_PREPROCESSOR_DEFINITIONS=$(inherited) NDEBUG=1;"
    """
    if not raw:
        return {}
    out = {}

    def _put(key, val):
        k = str(key).strip()
        if not re.fullmatch(r'[\w.]+(?:\[[^\]]+\])*', k):
            raise ValueError(f'Invalid Xcode build setting key: {k!r}')
        if isinstance(val, bool):
            out[k] = 'YES' if val else 'NO'
        elif isinstance(val, list):
            if not all(isinstance(x, (str, int, float)) for x in val):
                raise ValueError(f'Build setting list {k!r} must contain scalar values')
            out[k] = [str(x) for x in val]
        elif isinstance(val, (str, int, float)):
            out[k] = str(val).strip()
        else:
            raise ValueError(f'Invalid value type for Xcode build setting {k!r}')

    def _parse_expr(expr):
        for chunk in str(expr).split(';'):
            part = chunk.strip()
            if not part:
                continue
            if '=' not in part:
                raise ValueError(f'Expected KEY=VALUE in build setting override: {part!r}')
            k, v = part.split('=', 1)
            _put(k, v)

    if isinstance(raw, dict):
        for k, v in raw.items():
            _put(k, v)
    elif isinstance(raw, str):
        _parse_expr(raw)
    elif isinstance(raw, (list, tuple)):
        for item in raw:
            if not isinstance(item, str):
                raise ValueError(f'Expected KEY=VALUE string in build_settings list, got {type(item).__name__}')
            _parse_expr(item)
    else:
        raise ValueError(f'Unsupported build_settings override type: {type(raw).__name__}')
    return out


def parse_xcconfig(xcconfig_path, _seen=None, configuration='Debug', sdk_name='iphoneos'):
    p = Path(xcconfig_path).resolve()
    seen = set() if _seen is None else _seen
    if str(p) in seen or not p.is_file():
        return {}
    seen.add(str(p))

    merged = {}
    for raw_line in p.read_text(encoding='utf-8', errors='replace').splitlines():
        line = raw_line.strip()
        if not line or line.startswith('//'):
            continue
        inc = re.match(r'^#include\??\s+"([^"]+)"', line)
        if inc:
            inc_path = (p.parent / inc.group(1)).resolve()
            if not inc_path.is_file() and not line.startswith('#include?'):
                raise FileNotFoundError(inc_path)
            sub = parse_xcconfig(inc_path, seen, configuration, sdk_name)
            merged = _merge_settings(merged, sub)
            continue
        if '=' not in line:
            continue
        assignment = re.fullmatch(r'([\w.]+(?:\[[^\]]+\])*)\s*=(.*)', line)
        if not assignment:
            raise ValueError('Malformed xcconfig assignment: ' + line)
        k, v = assignment.groups()
        v = v.strip()
        # Strip trailing // comments only when preceded by whitespace (preserving URLs like https://...)
        comment_m = re.search(r'(?:^|\s)//', v)
        if comment_m:
            v = v[:comment_m.start()].strip()
        base_key = _condition(k, configuration, sdk_name)
        if not base_key:
            continue
        merged = _merge_settings(merged, {base_key: v})
    return merged


def _merge_settings(base, override, configuration='Debug', sdk_name='iphoneos'):
    """Merge Xcode buildSettings dictionaries, expanding $(inherited)."""
    out = dict(base)
    for k, v in override.items():
        k = _condition(k, configuration, sdk_name)
        if not k:
            continue
        prev = out.get(k)
        if isinstance(v, list):
            expanded = []
            for item in v:
                s = str(item)
                if s in ('$(inherited)', '${inherited}'):
                    if isinstance(prev, list):
                        expanded.extend(prev)
                    elif prev:
                        expanded.extend(_split_xcconfig_tokens(prev))
                else:
                    expanded.append(s)
            out[k] = expanded
        else:
            s = str(v)
            if '$(inherited)' in s or '${inherited}' in s:
                prev_str = ' '.join(prev) if isinstance(prev, list) else str(prev or '')
                s = s.replace('$(inherited)', prev_str).replace('${inherited}', prev_str).strip()
            out[k] = s
    return out


def _expand_vars(val, variables):
    def _sub_str(s):
        for _ in range(5):
            def repl(m):
                name = m.group(1) or m.group(2)
                return variables.get(name, m.group(0))
            nxt = re.sub(r'\$\(([^)]+)\)|\$\{([^}]+)\}', repl, s)
            if nxt == s:
                break
            s = nxt
        return s

    if isinstance(val, list):
        return [_sub_str(str(x)) for x in val]
    return _sub_str(str(val or ''))


# ---------------------------------------------------------------------------
# Parse Pods-*-frameworks.sh and Pods-*-resources.sh
# ---------------------------------------------------------------------------

def parse_pods_shell_script(script_path, configuration, variables):
    """Extract install_framework or install_resource paths for the given configuration."""
    p = Path(script_path)
    if not p.is_file():
        return []
    text = p.read_text(encoding='utf-8', errors='replace')
    cfg_lower = configuration.lower()
    in_cond = None
    cond_matches = True
    items = []
    for raw in text.splitlines():
        line = raw.strip()
        m_if = re.match(r'^if\s+\[\[\s*"\$CONFIGURATION"\s*==\s*"([^"]+)"\s*\]\]', line)
        if m_if:
            in_cond = m_if.group(1)
            cond_matches = (in_cond.lower() == cfg_lower)
            continue
        if line == 'fi' and in_cond is not None:
            in_cond = None
            cond_matches = True
            continue
        if not cond_matches:
            continue
        m_call = re.match(r'^install_(?:framework|resource)\s+"([^"]+)"', line)
        if m_call:
            raw_path = m_call.group(1)
            expanded = _expand_vars(raw_path, variables)
            # Also handle bare $VAR syntax used in CocoaPods shell scripts
            for k, v in variables.items():
                expanded = expanded.replace(f'${k}', v)
            if expanded not in items:
                items.append(expanded)
    return items


# ---------------------------------------------------------------------------
# High-level Xcode + CocoaPods project resolution
# ---------------------------------------------------------------------------

def _find_config(objects, config_list_id, configuration):
    cfg_list = objects.get(config_list_id, {})
    cfg_ids = cfg_list.get('buildConfigurations', [])
    by_name = {}
    for cid in cfg_ids:
        cobj = objects.get(cid, {})
        by_name[str(cobj.get('name', '')).lower()] = cobj
    want = configuration.lower()
    if want in by_name:
        return by_name[want]
    raise ValueError(f'Unknown configuration {configuration!r}, available: {list(by_name)}')


def _resolve_file_ref_path(objects, file_ref_id, project_dir):
    fobj = objects.get(file_ref_id, {})
    rel = fobj.get('path')
    if not rel:
        return None
    p = Path(rel)
    if p.is_absolute():
        return p
    parents = {c:k for k,v in objects.items() for c in v.get('children', [])}
    key = file_ref_id
    while key in parents and objects[key].get('sourceTree','<group>') == '<group>':
        key = parents[key]
        p = Path(objects[key].get('path','')) / p
    return (Path(project_dir) / p).resolve()


def resolve_ios_project_config(xcodeproj_path, configuration='Debug', target_name=None,
                               pods_dir=None, derived_products_dir=None, *,
                               resource_script=None, sdk_name='iphoneos',
                               xcconfig_files=(), build_settings=None):
    """Resolve supported Xcode + CocoaPods build settings for an iOS project target."""
    proj_p = Path(xcodeproj_path).resolve()
    if proj_p.is_dir() and (proj_p / 'project.pbxproj').is_file():
        pbx_p = proj_p / 'project.pbxproj'
        project_dir = proj_p.parent
    elif proj_p.is_file() and proj_p.name == 'project.pbxproj':
        pbx_p = proj_p
        project_dir = proj_p.parent.parent
    else:
        raise FileNotFoundError(f'Not a valid .xcodeproj or project.pbxproj: {xcodeproj_path}')

    pbx = parse_pbxproj(pbx_p)
    objects = pbx.get('objects', {})
    root_obj = objects.get(pbx.get('rootObject', ''), {})
    proj_cfg = _find_config(objects, root_obj.get('buildConfigurationList', ''), configuration)
    proj_settings = _merge_settings({}, proj_cfg.get('buildSettings', {}), configuration, sdk_name)

    targets = []
    for tid in root_obj.get('targets', []):
        tobj = objects.get(tid, {})
        if tobj.get('isa') != 'PBXNativeTarget':
            continue
        targets.append((tid, tobj))

    if not targets:
        raise ValueError(f'No PBXNativeTarget found in {pbx_p}')

    chosen = None
    if target_name:
        for tid, tobj in targets:
            if tobj.get('name') == target_name:
                chosen = (tid, tobj)
                break
        if not chosen:
            avail = [t[1].get('name') for t in targets]
            raise ValueError(f'Target {target_name!r} not found (available: {avail})')
    else:
        # Prefer com.apple.product-type.application
        for tid, tobj in targets:
            if tobj.get('productType') == 'com.apple.product-type.application':
                chosen = (tid, tobj)
                break
        chosen = chosen or targets[0]

    _, tobj = chosen
    t_name = str(tobj.get('name', ''))
    t_cfg = _find_config(objects, tobj.get('buildConfigurationList', ''), configuration)
    actual_cfg_name = str(t_cfg.get('name', configuration))

    pods_root = Path(pods_dir).resolve() if pods_dir else (project_dir / 'Pods').resolve()
    cfg_build_dir = (
        Path(derived_products_dir).resolve()
        if derived_products_dir
        else (project_dir / 'build' / f'{actual_cfg_name}-iphoneos').resolve()
    )

    xcconfig_path = None
    base_ref = t_cfg.get('baseConfigurationReference')
    if base_ref:
        cand = _resolve_file_ref_path(objects, base_ref, project_dir)
        if cand and cand.is_file():
            xcconfig_path = cand
    if not xcconfig_path:
        cand = pods_root / f'Target Support Files/Pods-{t_name}/Pods-{t_name}.{actual_cfg_name.lower()}.xcconfig'
        if cand.is_file():
            xcconfig_path = cand

    pod_settings = parse_xcconfig(xcconfig_path, configuration=configuration, sdk_name=sdk_name) if xcconfig_path else {}
    merged = _merge_settings(proj_settings, pod_settings)
    merged = _merge_settings(merged, t_cfg.get('buildSettings', {}), configuration, sdk_name)

    applied_xcconfigs = []
    for xc in (xcconfig_files or ()):
        xc_p = Path(xc)
        if not xc_p.is_absolute():
            xc_p = (project_dir / xc_p).resolve()
        else:
            xc_p = xc_p.resolve()
        if not xc_p.is_file():
            raise FileNotFoundError(f'Override xcconfig not found: {xc_p}')
        extra_xc = parse_xcconfig(xc_p, configuration=configuration, sdk_name=sdk_name)
        merged = _merge_settings(merged, extra_xc, configuration, sdk_name)
        applied_xcconfigs.append(str(xc_p))

    override_settings = parse_build_settings_override(build_settings)
    if override_settings:
        merged = _merge_settings(merged, override_settings, configuration, sdk_name)

    variables = {
        'SRCROOT': str(project_dir),
        'PROJECT_DIR': str(project_dir),
        'PODS_ROOT': str(pods_root),
        'PODS_CONFIGURATION_BUILD_DIR': str(cfg_build_dir),
        'PODS_XCFRAMEWORKS_BUILD_DIR': str(cfg_build_dir / 'XCFrameworkIntermediates'),
        'BUILT_PRODUCTS_DIR': str(cfg_build_dir),
        'CONFIGURATION': actual_cfg_name,
        'TARGET_NAME': t_name,
        'PRODUCT_NAME': t_name,
        'CURRENT_ARCH': 'arm64',
        'PLATFORM_NAME': 'iphoneos',
        'LLVM_TARGET_TRIPLE_VENDOR': 'apple',
        'SWIFT_PLATFORM_TARGET_PREFIX': 'ios',
        'LLVM_TARGET_TRIPLE_SUFFIX': '',
        'ARCHS_STANDARD': 'arm64',
    }

    variables.update({key:value for key,value in merged.items() if key not in variables and isinstance(value,str)})
    variables.setdefault('PODS_TARGET_SRCROOT', str(project_dir / t_name))
    # Build canonical compiler / swift / linker flags from merged Xcode settings
    opt_c = str(merged.get('GCC_OPTIMIZATION_LEVEL', '0' if actual_cfg_name.lower() == 'debug' else 's'))
    c_flags = [f'-O{opt_c}'] if opt_c else []
    for macro in _split_xcconfig_tokens(merged.get('GCC_PREPROCESSOR_DEFINITIONS', [])):
        m = _expand_vars(macro, variables)
        if m and m != '$(inherited)':
            c_flags.append(f'-D{m}')
    for f in _split_xcconfig_tokens(merged.get('OTHER_CFLAGS', [])):
        ef = _expand_vars(f, variables)
        if ef and ef != '$(inherited)':
            c_flags.append(ef)

    swift_opt = str(merged.get('SWIFT_OPTIMIZATION_LEVEL', '-Onone' if actual_cfg_name.lower() == 'debug' else '-Owholemodule'))
    swift_flags = []
    if swift_opt == '-Owholemodule':
        swift_flags.extend(['-O', '-whole-module-optimization'])
    elif swift_opt:
        swift_flags.append(swift_opt)
    for cond in _split_xcconfig_tokens(merged.get('SWIFT_ACTIVE_COMPILATION_CONDITIONS', [])):
        ec = _expand_vars(cond, variables)
        if ec and ec != '$(inherited)':
            swift_flags.extend(['-D', ec])
    for f in _split_xcconfig_tokens(merged.get('OTHER_SWIFT_FLAGS', [])):
        ef = _expand_vars(f, variables)
        if ef and ef != '$(inherited)':
            swift_flags.append(ef)

    ld_flags = []
    for f in _split_xcconfig_tokens(merged.get('OTHER_LDFLAGS', [])):
        ef = _expand_vars(f, variables)
        if ef and ef != '$(inherited)':
            ld_flags.append(ef)

    header_search = [
        _expand_vars(p, variables)
        for p in _split_xcconfig_tokens(merged.get('HEADER_SEARCH_PATHS', []))
        if p and p != '$(inherited)'
    ]
    framework_search = [
        _expand_vars(p, variables)
        for p in _split_xcconfig_tokens(merged.get('FRAMEWORK_SEARCH_PATHS', []))
        if p and p != '$(inherited)'
    ]
    library_search = [
        _expand_vars(p, variables)
        for p in _split_xcconfig_tokens(merged.get('LIBRARY_SEARCH_PATHS', []))
        if p and p != '$(inherited)'
    ]

    support_dir = pods_root / f'Target Support Files/Pods-{t_name}'
    embed_frameworks = parse_pods_shell_script(
        support_dir / f'Pods-{t_name}-frameworks.sh', actual_cfg_name, variables
    )
    resource_items = parse_pods_shell_script(
        resource_script or support_dir / f'Pods-{t_name}-resources.sh', actual_cfg_name, variables
    )

    return {
        'project': str(proj_p),
        'project_dir': str(project_dir),
        'target': t_name,
        'all_targets': [t[1].get('name') for t in targets],
        'configuration': actual_cfg_name,
        'xcconfig': str(xcconfig_path) if xcconfig_path else None,
        'bundle_id': _expand_vars(merged.get('PRODUCT_BUNDLE_IDENTIFIER', ''), variables),
        'mach_o_type': _expand_vars(merged.get('MACH_O_TYPE', ''), variables),
        'defines_module': _expand_vars(merged.get('DEFINES_MODULE', 'NO'), variables) == 'YES',
        'module_map': _expand_vars(merged.get('MODULEMAP_FILE', ''), variables),
        'module_name': _expand_vars(merged.get('PRODUCT_MODULE_NAME', t_name), variables),
        'product_name': _expand_vars(merged.get('PRODUCT_NAME', t_name), variables),
        'display_name': _expand_vars(merged.get('INFOPLIST_KEY_CFBundleDisplayName', ''), variables),
        'app_icon': _expand_vars(merged.get('ASSETCATALOG_COMPILER_APPICON_NAME', 'AppIcon'), variables) or 'AppIcon',
        'debug_information_format': _expand_vars(merged.get('DEBUG_INFORMATION_FORMAT', ''), variables),
        'strip_installed_product': _expand_vars(merged.get('STRIP_INSTALLED_PRODUCT', 'NO'), variables) == 'YES',
        'strip_style': _expand_vars(merged.get('STRIP_STYLE', 'non-global'), variables) or 'non-global',
        'applied_xcconfigs': applied_xcconfigs,
        'applied_build_settings': override_settings,
        'sdkroot': _expand_vars(merged.get('SDKROOT', 'iphoneos'), variables),
        'deployment_target': _expand_vars(merged.get('IPHONEOS_DEPLOYMENT_TARGET', '15.0'), variables),
        'info_plist': _expand_vars(merged.get('INFOPLIST_FILE', ''), variables),
        'entitlements': _expand_vars(merged.get('CODE_SIGN_ENTITLEMENTS', ''), variables),
        'bridging_header': _expand_vars(merged.get('SWIFT_OBJC_BRIDGING_HEADER', ''), variables),
        'marketing_version': _expand_vars(merged.get('MARKETING_VERSION', ''), variables),
        'current_project_version': _expand_vars(merged.get('CURRENT_PROJECT_VERSION', ''), variables),
        'prefix_header': _expand_vars(merged.get('GCC_PREFIX_HEADER',''), variables),
        'cxx_standard': _expand_vars(merged.get('CLANG_CXX_LANGUAGE_STANDARD',''), variables),
        'cxx_library': _expand_vars(merged.get('CLANG_CXX_LIBRARY',''), variables),
        'cxx_modules': _expand_vars(merged.get('CLANG_ENABLE_CXX_MODULES', 'NO'), variables) == 'YES',
        'clang_modules': _expand_vars(merged.get('CLANG_ENABLE_MODULES', 'NO'), variables) == 'YES',
        'clang_autolink': _expand_vars(merged.get('CLANG_MODULES_AUTOLINK', 'YES'), variables) != 'NO',
        'objc_arc': _expand_vars(merged.get('CLANG_ENABLE_OBJC_ARC', 'YES'), variables) != 'NO',
        'c_flags': c_flags,
        'swift_flags': swift_flags,
        'ld_flags': ld_flags,
        'header_search_paths': header_search,
        'framework_search_paths': framework_search,
        'library_search_paths': library_search,
        'embed_frameworks': embed_frameworks,
        'resource_items': resource_items,
        'metal_fast_math': str(merged.get('MTL_FAST_MATH','YES'))=='YES',
        'metal_options': [k for k in ('MTL_PREPROCESSOR_DEFINITIONS','OTHER_MTLFLAGS',
                                      'MTL_LANGUAGE_REVISION','MTL_COMPILER_FLAGS','MTL_MATH_MODE',
                                      'MTL_MATH_FP32_FUNCTIONS') if merged.get(k)],
    }


if __name__ == '__main__':
    import argparse
    ap = argparse.ArgumentParser(description='Inspect Xcode project + CocoaPods xcconfig settings')
    ap.add_argument('xcodeproj')
    ap.add_argument('--configuration', default='Debug')
    ap.add_argument('--target', default=None)
    ap.add_argument('--pods-dir', default=None)
    ap.add_argument('--xcconfig', dest='xcconfig_files', action='append', default=[])
    ap.add_argument('--build-setting', dest='build_settings', action='append', default=[])
    ns = ap.parse_args()
    print(json.dumps(resolve_ios_project_config(
        ns.xcodeproj, configuration=ns.configuration, target_name=ns.target, pods_dir=ns.pods_dir,
        xcconfig_files=ns.xcconfig_files, build_settings=ns.build_settings,
    ), indent=2, ensure_ascii=False))
