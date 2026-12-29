#!/usr/bin/env python3
"""Pure-Python stdlib Swift Compiler External Macro Plugin for Pure-Linux iOS builds.

Implements Swift's official length-prefixed JSON macro plugin protocol (protocol v7)
for `-load-plugin-executable <this>#SwiftUIMacros -load-plugin-executable <this>#PreviewsMacros`.

Provides Linux-native expansions for Apple's Xcode 16+/27+ macOS-only compiler macro plugins:
- SwiftUIMacros.StateMacro (@State): expands to SwiftUICore.State<Value> backing storage,
  projectedValue ($prop), plus @storageRestrictions(initializes:) / get / nonmutating set.
- SwiftUIMacros.EntryMacro (@Entry): expands EnvironmentValues / Transaction / FocusedValues /
  ContainerValues entry keys and subscript get/set accessors.
- PreviewsMacros.* (#Preview): expands design-time Xcode Canvas previews cleanly to empty.
"""
import json
import re
import struct
import sys

ACCESS_MODS = ('public', 'internal', 'fileprivate', 'private', 'open', 'package')


def _strip_comments_and_attrs(decl_src):
    """Strip single-line comments and leading @Attribute(...) clauses before access/var."""
    cleaned_lines = []
    for ln in decl_src.splitlines():
        # Strip // comments outside string literals (best-effort)
        in_str = False
        esc = False
        cut = len(ln)
        for i, ch in enumerate(ln):
            if esc:
                esc = False
                continue
            if ch == '\\' and in_str:
                esc = True
                continue
            if ch == '"':
                in_str = not in_str
            elif not in_str and ch == '/' and i + 1 < len(ln) and ln[i + 1] == '/':
                cut = i
                break
        part = ln[:cut].strip()
        if part:
            cleaned_lines.append(part)
    text = ' '.join(cleaned_lines)

    # Strip leading @Attr or @Attr(...) with balanced parens
    i = 0
    n = len(text)
    while i < n:
        while i < n and text[i].isspace():
            i += 1
        if i >= n or text[i] != '@':
            break
        i += 1
        while i < n and (text[i].isalnum() or text[i] in '._'):
            i += 1
        while i < n and text[i].isspace():
            i += 1
        if i < n and text[i] == '(':
            depth = 1
            i += 1
            while i < n and depth > 0:
                if text[i] == '(':
                    depth += 1
                elif text[i] == ')':
                    depth -= 1
                i += 1
    return text[i:].strip()


def _split_type_and_init(rest):
    """Split `: Type = Initializer` respecting nested (), [], <>, {} and string literals."""
    rest = rest.strip()
    typ = None
    init = None
    if rest.startswith(':'):
        # Scan until top-level '=' or '{'
        depth_p = depth_b = depth_a = depth_c = 0
        in_str = False
        esc = False
        eq_idx = None
        brace_idx = None
        for i in range(1, len(rest)):
            ch = rest[i]
            if esc:
                esc = False
                continue
            if ch == '\\' and in_str:
                esc = True
                continue
            if ch == '"':
                in_str = not in_str
                continue
            if in_str:
                continue
            if ch == '(':
                depth_p += 1
            elif ch == ')':
                depth_p = max(0, depth_p - 1)
            elif ch == '[':
                depth_b += 1
            elif ch == ']':
                depth_b = max(0, depth_b - 1)
            elif ch == '<':
                depth_a += 1
            elif ch == '>' and i > 0 and rest[i - 1] != '-':
                depth_a = max(0, depth_a - 1)
            elif ch == '{':
                if depth_p == depth_b == depth_a == depth_c == 0:
                    brace_idx = i
                    break
                depth_c += 1
            elif ch == '}':
                depth_c = max(0, depth_c - 1)
            elif ch == '=' and depth_p == depth_b == depth_a == depth_c == 0:
                # Ignore '==' or '=>'
                nxt = rest[i + 1] if i + 1 < len(rest) else ''
                if nxt not in ('=', '>'):
                    eq_idx = i
                    break
        if eq_idx is not None:
            typ = rest[1:eq_idx].strip()
            init = rest[eq_idx + 1:].strip()
        elif brace_idx is not None:
            typ = rest[1:brace_idx].strip()
        else:
            typ = rest[1:].strip()
    elif rest.startswith('='):
        init = rest[1:].strip()
    return typ or None, init or None


def _parse_var_decl(decl_src):
    """Parse `(access, name, type, init)` from a Swift property declaration."""
    cleaned = _strip_comments_and_attrs(decl_src)
    # Match optional access modifier(s) (e.g. `private(set) public var ...`)
    m = re.match(
        r'^(?:(?P<acc>public|internal|fileprivate|private|open|package)(?:\s*\(\s*set\s*\))?\s+)*'
        r'(?:static\s+|class\s+|weak\s+|unowned\s+|lazy\s+)*'
        r'var\s+(?P<name>`?[A-Za-z_][A-Za-z0-9_]*`?)\s*(?P<rest>.*)$',
        cleaned,
        re.S,
    )
    if not m:
        return None, None, None, None
    acc = m.group('acc')
    name = m.group('name').strip('`')
    typ, init = _split_type_and_init(m.group('rest'))
    return acc, name, typ, init


def _is_optional_type(typ):
    if not typ:
        return False
    t = typ.strip()
    return t.endswith('?') or t.endswith('!') or t.startswith('Optional<') or t.startswith('Swift.Optional<')


def expand_state_macro(role, decl_src):
    acc, name, typ, init = _parse_var_decl(decl_src)
    if not name:
        return None
    # Swift @State on an Optional without an explicit initializer defaults to nil
    effective_init = init
    if effective_init is None and _is_optional_type(typ):
        effective_init = 'nil'
    proj_acc = f'{acc} ' if acc in ('public', 'internal', 'fileprivate', 'private') else ''

    if role == 'peer':
        if typ and effective_init is not None:
            backing = f'private var _{name}: SwiftUICore.State<{typ}> = SwiftUICore.State(wrappedValue: {effective_init})'
            proj = f'{proj_acc}var ${name}: SwiftUICore.Binding<{typ}> {{ _{name}.projectedValue }}'
            return backing + '\n' + proj
        if typ:
            backing = f'private var _{name}: SwiftUICore.State<{typ}>'
            proj = f'{proj_acc}var ${name}: SwiftUICore.Binding<{typ}> {{ _{name}.projectedValue }}'
            return backing + '\n' + proj
        if effective_init is not None:
            return f'private var _{name} = SwiftUICore.State(wrappedValue: {effective_init})'
        return None

    if role == 'accessor':
        if effective_init is not None:
            return (
                f'@storageRestrictions(initializes: _{name})\n'
                f'init(initialValue) {{\n'
                f'    _{name} = SwiftUICore.State(wrappedValue: initialValue)\n'
                f'}}\n'
                f'get {{\n'
                f'    _{name}.wrappedValue\n'
                f'}}\n'
                f'nonmutating set {{\n'
                f'    _{name}.wrappedValue = newValue\n'
                f'}}'
            )
        return (
            f'get {{\n'
            f'    _{name}.wrappedValue\n'
            f'}}\n'
            f'nonmutating set {{\n'
            f'    _{name}.wrappedValue = newValue\n'
            f'}}'
        )
    return None


def _entry_key_protocol(lexical_context):
    """Select the SwiftUI key protocol matching the enclosing extension type."""
    ctx_text = ' '.join((item.get('source') or '') for item in (lexical_context or []))
    if 'Transaction' in ctx_text:
        return 'SwiftUICore.TransactionKey'
    if 'FocusedValues' in ctx_text:
        return 'SwiftUI.FocusedValueKey'
    if 'ContainerValues' in ctx_text:
        return 'SwiftUICore.ContainerValueKey'
    return 'SwiftUICore.EnvironmentKey'


def expand_entry_macro(role, decl_src, lexical_context=None):
    _acc, name, typ, init = _parse_var_decl(decl_src)
    if not name:
        return None
    key_name = f'__Key_{name}'
    key_proto = _entry_key_protocol(lexical_context)
    if role == 'peer':
        if key_proto == 'SwiftUI.FocusedValueKey':
            val_type = typ or 'Any'
            if val_type.endswith('?'):
                val_type = val_type[:-1].strip()
            return f'private struct {key_name}: {key_proto} {{\n    typealias Value = {val_type}\n}}'
        if typ and init is not None:
            return (
                f'private struct {key_name}: {key_proto} {{\n'
                f'    typealias Value = {typ}\n'
                f'    static let defaultValue: Value = {init}\n'
                f'}}'
            )
        if init is not None:
            return (
                f'private struct {key_name}: {key_proto} {{\n'
                f'    static let defaultValue = {init}\n'
                f'}}'
            )
        if typ and _is_optional_type(typ):
            return (
                f'private struct {key_name}: {key_proto} {{\n'
                f'    typealias Value = {typ}\n'
                f'    static let defaultValue: Value = nil\n'
                f'}}'
            )
        return None

    if role == 'accessor':
        return (
            f'get {{\n'
            f'    self[{key_name}.self]\n'
            f'}}\n'
            f'set {{\n'
            f'    self[{key_name}.self] = newValue\n'
            f'}}'
        )
    return None


def handle_message(msg):
    if 'getCapability' in msg:
        return {'getCapabilityResult': {'capability': {'protocolVersion': 7}}}

    if 'expandFreestandingMacro' in msg:
        req = msg['expandFreestandingMacro']
        mod = (req.get('macro') or {}).get('moduleName', '')
        if mod == 'PreviewsMacros':
            return {'expandMacroResult': {'expandedSource': '', 'diagnostics': []}}
        raise ValueError(f"Unsupported Swift macro: {req.get('macro')}")

    if 'expandAttachedMacro' in msg:
        req = msg['expandAttachedMacro']
        macro = req.get('macro') or {}
        mod = macro.get('moduleName', '')
        typ_name = macro.get('typeName', '')
        role = req.get('macroRole', '')
        decl_src = (req.get('declSyntax') or {}).get('source', '')
        lexical_context = req.get('lexicalContext') or []
        if mod == 'SwiftUIMacros' and typ_name == 'StateMacro':
            expanded = expand_state_macro(role, decl_src)
            return {'expandMacroResult': {'expandedSource': expanded, 'diagnostics': []}}
        if mod == 'SwiftUIMacros' and typ_name == 'EntryMacro':
            expanded = expand_entry_macro(role, decl_src, lexical_context=lexical_context)
            return {'expandMacroResult': {'expandedSource': expanded, 'diagnostics': []}}
        if mod == 'PreviewsMacros':
            return {'expandMacroResult': {'expandedSource': None, 'diagnostics': []}}
        raise ValueError(f"Unsupported Swift macro: {req.get('macro')}")

    return {}


def main():
    stdin_buf = sys.stdin.buffer
    stdout_buf = sys.stdout.buffer
    while True:
        hdr = stdin_buf.read(8)
        if len(hdr) < 8:
            break
        size = struct.unpack('<Q', hdr)[0]
        payload = stdin_buf.read(size)
        if len(payload) < size:
            break
        msg = json.loads(payload.decode('utf-8'))
        resp = handle_message(msg)
        raw = json.dumps(resp).encode('utf-8')
        stdout_buf.write(struct.pack('<Q', len(raw)) + raw)
        stdout_buf.flush()


if __name__ == '__main__':
    main()
