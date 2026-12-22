from copy import deepcopy
from pathlib import Path
import sys
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
from haprepair.devices import import_android
from haprepair.evidence import import_haptest,read_json
from stage5_native_dialogs import confirmation_action


class NativeConfirmationTests(unittest.TestCase):
    def setUp(self):
        xml=(ROOT/'tests/fixtures/stage5-android-delete-confirm.xml').read_text(encoding='utf-8')
        self.android=import_android(xml,'observed-delete-dialog',752,1632)
        self.harmony=import_haptest(read_json(ROOT/'tests/fixtures/stage5-harmony-delete-confirm.json'),'observed-delete-dialog')

    def test_android_uses_observed_cancel_and_ok_centers(self):
        self.assertEqual(confirmation_action(self.android,'android',False),['shell','input','tap','473','953'])
        self.assertEqual(confirmation_action(self.android,'android',True),['shell','input','tap','613','953'])

    def test_harmony_uses_observed_labels_inside_alert(self):
        self.assertEqual(confirmation_action(self.harmony,'harmony',False),['shell','uitest','uiInput','click','380','1477'])
        self.assertEqual(confirmation_action(self.harmony,'harmony',True),['shell','uitest','uiInput','click','937','1477'])

    def test_wrong_message_and_ambiguous_button_are_rejected(self):
        wrong=deepcopy(self.android)
        next(n for n in wrong['nodes'] if n.get('resource_id')=='android:id/message')['text']='Delete all files?'
        with self.assertRaises(ValueError):confirmation_action(wrong,'android',True)
        duplicate=deepcopy(self.android)
        duplicate['nodes'].append(deepcopy(next(n for n in duplicate['nodes'] if n.get('resource_id')=='android:id/button1')))
        with self.assertRaises(ValueError):confirmation_action(duplicate,'android',True)

    def test_disabled_button_and_invalid_choice_are_rejected(self):
        disabled=deepcopy(self.android)
        next(n for n in disabled['nodes'] if n.get('resource_id')=='android:id/button1')['enabled']=False
        with self.assertRaises(ValueError):confirmation_action(disabled,'android',True)
        with self.assertRaises(ValueError):confirmation_action(self.android,'android','yes')


if __name__=='__main__':unittest.main()
