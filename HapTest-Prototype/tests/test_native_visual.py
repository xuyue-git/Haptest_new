from pathlib import Path
import tempfile
import unittest

from PIL import Image, ImageDraw
from haprepair.native_visual import validate_native_visual


class NativeVisualTests(unittest.TestCase):
    def fixture(self, root):
        reference = Image.new('RGB', (200, 360), '#e9f3fb')
        draw = ImageDraw.Draw(reference)
        draw.rectangle((16, 20, 180, 66), fill='#124372')
        draw.ellipse((40, 94, 164, 210), fill='#20a050')
        draw.rectangle((20, 270, 180, 320), fill='#392078')
        reference.save(root/'web.png')
        native = Image.new('RGB', (200, 420), '#111111')
        native.paste(reference, (0, 24))
        native.save(root/'before.png')
        native.save(root/'after.png')
        evidence = {'viewport': {'width':200, 'height':360}, 'nodes':[
            {'key':'save', 'clickable':True, 'occlusion_observed':True,
             'rect':{'x':20, 'y':270, 'width':160, 'height':50}}]}
        return native, reference, evidence

    def validate(self, root, evidence):
        return validate_native_visual(root/'web.png', root/'before.png', root/'after.png',
                                      {'x':0,'y':30,'width':200,'height':360}, evidence)

    def test_upright_registered_frame_passes(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _, _, evidence = self.fixture(root)
            result = self.validate(root, evidence)
            self.assertEqual(result['status'], 'passed')
            self.assertEqual(result['registration']['offset'], [0,-6])

    def test_rotated_blank_and_changed_scene_never_pass(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            native, reference, evidence = self.fixture(root)
            native.paste(reference.rotate(180), (0,24))
            native.save(root/'before.png'); native.save(root/'after.png')
            self.assertEqual(self.validate(root,evidence)['status'], 'failed')
            Image.new('RGB',(200,360),'white').save(root/'web.png')
            self.assertEqual(self.validate(root,evidence)['status'], 'incomplete')
            self.fixture(root)
            Image.new('RGB',(200,420),'black').save(root/'after.png')
            self.assertEqual(self.validate(root,evidence)['status'], 'incomplete')

    def test_small_cover_on_interactive_center_is_not_hidden_by_global_mean(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            native, _, evidence = self.fixture(root)
            ImageDraw.Draw(native).rectangle((92,310,108,328),fill='white')
            native.save(root/'before.png'); native.save(root/'after.png')
            result = self.validate(root,evidence)
            self.assertEqual(result['status'], 'failed')
            self.assertFalse(result['controls'][0]['passed'])
