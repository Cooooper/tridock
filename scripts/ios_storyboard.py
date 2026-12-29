"""Compile a fixed-frame launch storyboard into UIKit's split NIBArchive format."""
import math
from pathlib import Path
import plistlib
import re
import struct
import xml.etree.ElementTree as ET


def _index(n):
    data = bytearray()
    while n >= 128:
        data.append(n & 127)
        n >>= 7
    data.append(n | 128)
    return data


def _value(value):
    if value is None:
        return bytes([9])
    if isinstance(value, bool):
        return bytes([5 if value else 4])
    if isinstance(value, int):
        return struct.pack('<BB', 0, value) if value < 256 else struct.pack('<BH', 1, value)
    if isinstance(value, tuple):
        value = struct.pack('<B' + 'd'*len(value), 7, *value)
    if isinstance(value, bytes):
        return bytes([8]) + _index(len(value)) + value
    raise ValueError('Unsupported NIB value')


class Object:
    def __init__(self, name, **fields):
        self.name = name
        self.fields = list(fields.items())

    def add(self, **fields):
        self.fields.extend(fields.items())


def _string(text):
    return Object('NSString', **{'NS.bytes': text.encode()})


def _array(items, mutable=False):
    obj = Object('NSMutableArray' if mutable else 'NSArray', NSInlinedValue=True)
    obj.fields.extend(('UINibEncoderEmptyKey', v) for v in items)
    return obj


def _encode(root):
    objects, keys, classes = {}, {}, {}
    parents = {'_UILayoutGuide': 'UIView', '_UILayoutSupportConstraint': 'NSLayoutConstraint',
               'UIColor': 'NSColor'}

    def visit(obj):
        if obj in objects:
            return
        objects[obj] = len(objects)
        classes.setdefault(obj.name, len(classes))
        for _, child in obj.fields:
            if isinstance(child, Object):
                visit(child)

    visit(root)
    for name in list(classes):
        if name in parents:
            classes.setdefault(parents[name], len(classes))
    records, names, fields, types = (bytearray() for _ in range(4))
    count = 0
    for obj in objects:
        records.extend(_index(classes[obj.name]) + _index(count) + _index(len(obj.fields)))
        for key, item in obj.fields:
            fields.extend(_index(keys.setdefault(key, len(keys))))
            if isinstance(item, Object):
                fields.extend(struct.pack('<BI', 10, objects[item]))
            elif isinstance(item, float):
                fields.extend(struct.pack('<Bd' if key.endswith('-Double') else '<Bf',
                                          7 if key.endswith('-Double') else 6, item))
            else:
                fields.extend(_value(item))
            count += 1
    for key in keys:
        data = key.encode()
        names.extend(_index(len(data)) + data)
    for name in classes:
        data = name.encode() + b'\0'
        types.extend(_index(len(data)) + _index(int(name in parents)))
        if name in parents:
            types.extend(struct.pack('<I', classes[parents[name]]))
        types.extend(data)
    header = bytearray(struct.pack('<10sII', b'NIBArchive', 1, 10))
    body = bytearray()
    for size, section in [(len(objects),records),(len(keys),names),(count,fields),(len(classes),types)]:
        header.extend(struct.pack('<II', size, 50+len(body)))
        body.extend(section)
    return header + body + b'LNE\0'


def _proxy(name):
    return Object('UIProxyObject', UIProxiedObjectIdentifier=_string(name))


def _outlet(label, source, destination):
    return Object('UIRuntimeOutletConnection', UILabel=_string(label),
                  UISource=source, UIDestination=destination)


def _archive(top, objects, outlets):
    empty = _array([])
    return _encode(Object('NSObject', UINibTopLevelObjectsKey=_array(top), UINibObjectsKey=_array(objects),
                          UINibConnectionsKey=_array(outlets), UINibVisibleWindowsKey=empty,
                          UINibAccessibilityConfigurationsKey=empty, UINibTraitStorageListsKey=empty,
                          UINibKeyValuePairsKey=empty, IBUINibLNEVersionKey=1))


def _controller(name):
    owner, first, scene = map(_proxy, ['IBFilesOwner','IBFirstResponder','UIStoryboardPlaceholder'])
    kind = _string('UIViewController')
    vc = Object('UIClassSwapper', UIExternalObjectsTableForViewLoading=Object('NSDictionary',NSInlinedValue=True),
                UINibName=_string(name), UIClassName=kind, UIOriginalClassName=kind)
    objects = [owner,first,scene,vc]
    return _archive(objects,objects,[_outlet('storyboard',vc,scene),_outlet('sceneViewController',owner,vc)])


def _guide(view, edge):
    guide = Object('_UILayoutGuide', UIDeepDrawRect=True, UIOpaque=True, UIHidden=True, UIAutoresizeSubviews=True,
                   UIViewDoesNotTranslateAutoresizingMaskIntoConstraints=True)

    def constraint(first, attr, second=None, support=False):
        c = Object('_UILayoutSupportConstraint' if support else 'NSLayoutConstraint',
                   NSFirstItem=first, NSFirstAttributeV2=attr, NSFirstAttribute=attr)
        if second is not None:
            c.add(NSSecondItem=second, NSSecondAttributeV2=attr, NSSecondAttribute=attr)
        c.add(NSShouldBeArchived=True)
        if support:
            c.add(NSPriority=999)
        return c

    rules = [constraint(guide,5,view)]
    if edge == 'top':
        rules.extend([constraint(guide,3,view),constraint(guide,8)])
    else:
        rules.extend([constraint(guide,8),constraint(view,4,guide)])
    guide.add(UIViewAutolayoutConstraints=_array([constraint(guide,7,support=True)],True),
              UIViewSemanticContentAttribute=0,UIViewLargeContentStoredProperties=None,
              _UILayoutGuideIdentifier=_string('_UIViewController'+edge.title()),
              _UILayoutGuideConstraintsToRemove=_array(rules))
    return guide, rules


def _check(node, tags=(), attrs=()):
    if any(c.tag not in tags for c in node) or set(node.attrib)-set(attrs):
        raise ValueError('Unsupported launch screen element or attribute in ' + node.tag)


def _one(node, tag):
    items = node.findall(tag)
    if len(items)!=1:
        raise ValueError('Expected exactly one ' + tag)
    return items[0]


def _number(node, attr):
    x = float(node.get(attr,'nan'))
    if not math.isfinite(x):
        raise ValueError('Invalid ' + attr)
    return x


def _frame(node):
    frame = _one(node,'rect')
    _check(frame,attrs=['key','x','y','width','height'])
    x,y,w,h = [_number(frame,k) for k in ('x','y','width','height')]
    if frame.get('key')!='frame' or min(w,h)<=0:
        raise ValueError('Invalid launch screen frame')
    return dict(UIBounds=(0.,0.,w,h),UICenter=(x+w/2,y+h/2))


def _mask(node):
    m = _one(node,'autoresizingMask')
    keys = ['flexibleMinX','widthSizable','flexibleMaxX','flexibleMinY','heightSizable','flexibleMaxY']
    _check(m,attrs=['key',*keys])
    if m.get('key')!='autoresizingMask' or any(m.get(k,'NO') not in ('YES','NO') for k in keys):
        raise ValueError('Invalid autoresizing mask')
    return sum(1 << i for i,k in enumerate(keys) if m.get(k)=='YES')


def _background(node):
    _check(node,attrs=['key','red','green','blue','alpha','colorSpace','customColorSpace'])
    if (node.get('key')!='backgroundColor' or node.get('customColorSpace')!='sRGB'
            or node.get('colorSpace')!='custom'):
        raise ValueError('Only explicit sRGB background colors supported')
    rgba = [_number(node,key) for key in ('red','green','blue','alpha')]
    if any(not 0<=v<=1 for v in rgba):
        raise ValueError('Invalid RGBA component')
    color = Object('UIColor',UIColorComponentCount=4)
    for key,v in zip(('UIRed','UIGreen','UIBlue','UIAlpha'),rgba):
        color.fields.append((key,v))
        if struct.unpack('<f',struct.pack('<f',v))[0]!=v:
            color.fields.append((key+'-Double',v))
    color.add(NSRGB=' '.join(format(v,'.3g') for v in (rgba[:3] if rgba[3]==1 else rgba)).encode(),
              NSColorSpace=2)
    return color


def _image(node, resources):
    _check(node,['rect','autoresizingMask'],['clipsSubviews','userInteractionEnabled','contentMode',
           'horizontalHuggingPriority','verticalHuggingPriority','fixedFrame','image',
           'translatesAutoresizingMaskIntoConstraints','id'])
    name = node.get('image')
    modes = ['scaleToFill','scaleAspectFit','scaleAspectFill','redraw','center','top','bottom',
             'left','right','topLeft','topRight','bottomLeft','bottomRight']
    if (not name or name not in resources or node.get('fixedFrame')!='YES'
            or node.get('translatesAutoresizingMaskIntoConstraints')!='NO'
            or node.get('userInteractionEnabled')!='NO' or node.get('clipsSubviews')!='YES'):
        raise ValueError('Unsupported fixed image configuration')
    h,v = (_number(node,key+'HuggingPriority') for key in ['horizontal','vertical'])
    placeholder = Object('UIImageNibPlaceholder', UIImageWidth=1., UIImageHeight=1.,
                         UIResourceName=_string(name), UISystemSymbolResourceName=None,
                         UISymbolImageConfiguration=None, UIResourceCatalogName=None)
    return Object('UIImageView',**_frame(node),UIDeepDrawRect=True,UIOpaque=True,
                  UIUserInteractionDisabled=True,UIAutoresizeSubviews=True,UIAutoresizingMask=_mask(node),
                  UIContentMode=modes.index(node.get('contentMode')),UIClipsToBounds=True,
                  UIViewContentHuggingPriority=_string('{%g, %g}'%(h,v)),UIViewSemanticContentAttribute=0,
                  UIViewLargeContentStoredProperties=None,UIImage=placeholder)


def compile_launch_screen(source, dest):
    """Accept only the fixed-frame UIKit launch subset; never discard unknown views or rules."""
    doc = ET.parse(source).getroot()
    if (doc.tag!='document' or doc.get('launchScreen')!='YES' or doc.get('targetRuntime')!='iOS.CocoaTouch'
            or doc.get('useAutolayout')!='YES' or doc.get('useTraitCollections')!='YES'):
        raise ValueError('Requires UIKit auto layout launch storyboard')
    _check(doc,['device','dependencies','scenes','resources'],['type','version','toolsVersion','targetRuntime',
           'propertyAccessControl','useAutolayout','launchScreen','useTraitCollections','colorMatched','initialViewController'])
    scenes = _one(doc,'scenes')
    _check(scenes,['scene'])
    scene = _one(scenes,'scene')
    _check(scene,['objects','point'],['sceneID'])
    nodes = _one(scene,'objects')
    _check(nodes,['viewController','placeholder'])
    vc = _one(nodes,'viewController')
    _check(vc,['layoutGuides','view'],['id','sceneMemberID'])
    if _one(nodes,'placeholder').get('placeholderIdentifier')!='IBFirstResponder':
        raise ValueError('Expected first responder')
    layout = _one(vc,'layoutGuides')
    _check(layout,['viewControllerLayoutGuide'])
    if [g.get('type') for g in layout]!=['top','bottom']:
        raise ValueError('Unsupported layout guides')
    root = _one(vc,'view')
    _check(root,['rect','autoresizingMask','subviews','color'],['key','contentMode','id'])
    if root.get('key')!='view' or root.get('contentMode')!='scaleToFill':
        raise ValueError('Unsupported root view')
    controller, view_id = vc.get('id',''),root.get('id','')
    if doc.get('initialViewController')!=controller or not all(
            re.fullmatch('[A-Za-z0-9_-]+',i) for i in [controller,view_id]):
        raise ValueError('Invalid scene identifiers')
    entry = 'UIViewController-'+controller
    view_name = controller+'-view-'+view_id
    resources = _one(doc,'resources')
    _check(resources,['image'])
    names = {i.get('name') for i in resources}
    subviews = _one(root,'subviews')
    _check(subviews,['imageView'])
    image = _image(_one(subviews,'imageView'),names)
    owner, first = map(_proxy,['IBFilesOwner','IBFirstResponder'])
    view = Object('UIView',**_frame(root))
    top, a = _guide(view,'top')
    bottom, b = _guide(view,'bottom')
    view.add(UISubviews=_array([image,top,bottom],True), UIBackgroundColor=_background(_one(root,'color')),
             UIDeepDrawRect=True,UIOpaque=True,UIAutoresizeSubviews=True,UIAutoresizingMask=_mask(root),
             UIViewAutolayoutConstraints=_array(a+b,True),UIViewSemanticContentAttribute=0,
             UIViewLargeContentStoredProperties=None)
    main = [owner,first,view]
    data = _archive(main,main+[top,bottom,image],[_outlet('view',owner,view)])
    meta = dict(UIViewControllerIdentifiersToNibNames={entry:entry},
                UIStoryboardDesignatedEntryPointIdentifier=entry,UIStoryboardVersion=1)
    dest = Path(dest)
    dest.mkdir(parents=True,exist_ok=False)
    (dest/(view_name+'.nib')).write_bytes(data)
    (dest/(entry+'.nib')).write_bytes(_controller(view_name))
    (dest/'Info.plist').write_bytes(plistlib.dumps(meta,fmt=plistlib.FMT_BINARY,sort_keys=False))
    return dest
