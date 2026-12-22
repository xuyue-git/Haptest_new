"""Bounded raster registration of a measured WebView frame, never the system chrome."""
from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageChops, ImageStat

from .repair import digest


def error(left, right):
    return sum(ImageStat.Stat(ImageChops.difference(left, right)).mean)/3


def validate_native_visual(web: Path, before: Path, after: Path, frame: dict, evidence: dict) -> dict:
    result = {'status':'incomplete',
              'scope':'Measured WebView raster and visible interactive center patches; system bars excluded.',
              'thresholds':{'frame_mae':6, 'center_mae':8, 'stability_mae':3,
                            'orientation_margin':3, 'registration_x_pixels':16, 'registration_y_pixels':64},
              'image_hashes':{label:digest(path.read_bytes()) for label,path in
                              [('web',web),('native_before',before),('native_after',after)]}}
    if (not isinstance(frame,dict) or not all(isinstance(frame.get(k),(int,float)) and math.isfinite(frame[k])
                                             for k in ('x','y','width','height'))
            or min(frame['width'],frame['height']) <= 0):
        raise ValueError('Measured native WebView frame required')
    with Image.open(web) as opened:
        reference = opened.convert('RGB')
    with Image.open(before) as opened:
        native = opened.convert('RGB')
    with Image.open(after) as opened:
        post = opened.convert('RGB')
    if native.size != post.size:
        result['reason'] = 'Native raster dimensions changed'
        return result
    if max(ImageStat.Stat(reference).stddev) < 15:
        result['reason'] = 'Reference lacks enough variation to establish orientation'
        return result
    original_native, original_post = native, post
    # CDP rasterizes at device pixel ratio. Rounding the UI tree's frame size and
    # then resizing that bitmap would distort text; compare its physical pixels.
    raster_size = reference.size
    width_delta = raster_size[0]-frame['width']
    height_delta = raster_size[1]-frame['height']
    result['raster_width_delta_pixels'] = width_delta
    result['raster_height_delta_pixels'] = height_delta
    if max(abs(width_delta),abs(height_delta)) > 2*frame['width']/evidence['viewport']['width']:
        result['reason'] = 'DOM raster aspect and measured native frame disagree by more than two CSS pixels'
        return result
    scale = min(1,320/frame['width'])
    size = (round(raster_size[0]*scale), round(raster_size[1]*scale))
    native = native.resize((round(native.width*scale),round(native.height*scale)))
    post = post.resize(native.size)
    references = {angle:reference.rotate(angle,expand=True).resize(size) for angle in (0,90,180,270)}
    x, y = round(frame['x']*scale), round(frame['y']*scale)
    max_x, max_y = round(16*scale), round(64*scale)
    best = {}
    # Registration is deliberately small and recorded; large displacement stays failed.
    for dx in range(-max_x,max_x+1):
        for dy in range(-max_y,max_y+1):
            box = (x+dx,y+dy,x+dx+size[0],y+dy+size[1])
            if box[0] < 0 or box[1] < 0 or box[2] > native.width or box[3] > native.height:
                continue
            crop = native.crop(box)
            for angle, candidate in references.items():
                score = error(crop,candidate)
                if angle not in best or score < best[angle]['mae']:
                    best[angle] = {'mae':score,'box':box,'offset':[round(dx/scale),round(dy/scale)]}
    if len(best) != 4:
        result['reason'] = 'Native frame has no complete in-bounds registration'
        return result
    winner = min(best,key=lambda angle:best[angle]['mae'])
    chosen = best[winner]
    result['registration'] = {'orientation_degrees':winner, 'offset':chosen['offset'],
                              'mae_by_orientation':{str(angle):round(item['mae'],3) for angle,item in best.items()},
                              'comparison_width':size[0]}
    result['stability_mae'] = round(error(native.crop(chosen['box']),post.crop(chosen['box'])),3)
    if result['stability_mae'] > 3:
        result['reason'] = 'Sequential native images do not establish a stable scene'
        return result
    if winner != 0:
        result.update(status='failed',reason='Native WebView raster has a different orientation')
        return result
    margin = min(best[angle]['mae'] for angle in (90,180,270))-chosen['mae']
    if margin < 3:
        result['reason'] = 'Orientation is ambiguous'
        return result
    # Downsampling quantizes translation and can move small text by one sample.
    # Refine at physical resolution and compare center patches without resizing.
    full_reference = reference.resize(raster_size)
    radius = math.ceil(1/scale)
    center_x,center_y = chosen['box'][0]/scale,chosen['box'][1]/scale
    refined = None
    for px in range(max(0,round(center_x)-radius),min(original_native.width-raster_size[0],round(center_x)+radius)+1):
        for py in range(max(0,round(center_y)-radius),min(original_native.height-raster_size[1],round(center_y)+radius)+1):
            if abs(px-frame['x']) > 16 or abs(py-frame['y']) > 64:
                continue
            box = (px,py,px+raster_size[0],py+raster_size[1])
            score = error(original_native.crop(box),full_reference)
            if refined is None or score < refined[0]:
                refined = (score,box)
    if refined is None:
        result['reason'] = 'Physical registration could not be refined within bounds'
        return result
    score, box = refined
    result['registration'].update(offset=[round(box[0]-frame['x']),round(box[1]-frame['y'])],
                                  physical_mae=round(score,3))
    crop,post_crop = original_native.crop(box),original_post.crop(box)
    size = raster_size
    viewport = evidence['viewport']
    controls = []
    for node in evidence['nodes']:
        if not node.get('clickable') or not node.get('occlusion_observed'):
            continue
        r = node['rect']
        cx, cy = (r['x']+r['width']/2)*size[0]/viewport['width'], (r['y']+r['height']/2)*size[1]/viewport['height']
        half_w, half_h = min(24,max(3,r['width']*size[0]/viewport['width']/6)), min(24,max(3,r['height']*size[1]/viewport['height']/4))
        box = (max(0,round(cx-half_w)),max(0,round(cy-half_h)),min(size[0],round(cx+half_w)),min(size[1],round(cy+half_h)))
        if box[0] >= box[2] or box[1] >= box[3]:
            result['reason'] = 'Interactive center has no visible raster patch'
            return result
        mae = error(crop.crop(box),full_reference.crop(box))
        stability = error(crop.crop(box),post_crop.crop(box))
        controls.append({'node':node['key'], 'mae':round(mae,3), 'stability_mae':round(stability,3),
                         'passed':mae <= 8 and stability <= 3})
    result['controls'] = controls
    if not controls:
        result['reason'] = 'No visible interactive centers measured'
        return result
    if any(control['stability_mae'] > 3 for control in controls):
        result['reason'] = 'Interactive patches changed between native images'
        return result
    result['status'] = 'passed' if score <= 6 and all(control['passed'] for control in controls) else 'failed'
    return result
