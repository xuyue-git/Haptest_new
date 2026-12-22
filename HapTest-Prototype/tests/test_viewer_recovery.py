import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


FIXTURE = r'''
const assert = require('node:assert/strict');
const Module = require('node:module');
const load = Module._load;
const mode = process.env.HAPTEST_RECOVERY_CASE;
let reads = 0, connects = 0;
class Device {
    constructor() { this.options = {}; this.ready = false; }
    async connect(hap) {
        assert.equal(hap.hapFile, undefined, 'Recovery must not install a HAP');
        connects++;
        this.ready = true;
    }
    async getCurrentPage() {
        reads++;
        if (mode === 'layout') throw new Error('Invalid layout');
        if (!this.ready || mode === 'persistent') {
            const error = new Error('write after end');
            error.code = 'ERR_STREAM_WRITE_AFTER_END';
            throw error;
        }
        return { page: 'unchanged-business-state' };
    }
}
Module._load = function(name, parent, main) {
    if (name.endsWith('/lib/device/device')) return { Device };
    if (name.endsWith('/lib/utils/logger')) return { HapTestLogger: { configure() {} } };
    if (name.endsWith('/lib/ui/ui_viewer_server')) return {
        async startUIViewerServer() {
            const device = new Device();
            const hap = { bundleName: 'fixture' };
            if (mode === 'install') hap.hapFile = 'fixture.hap';
            if (mode === 'transport') {
                const page = await device.getCurrentPage(hap);
                assert.equal(page.page, 'unchanged-business-state');
                assert.equal(reads, 2);
                assert.equal(connects, 1);
            } else {
                await assert.rejects(() => device.getCurrentPage(hap));
                assert.equal(reads, mode === 'persistent' ? 2 : 1);
                assert.equal(connects, mode === 'persistent' ? 1 : 0);
            }
        }
    };
    return load.call(this, name, parent, main);
};
'''


@unittest.skipUnless(shutil.which('node'), 'Node viewer runtime')
class ViewerRecoveryTests(unittest.TestCase):
    def run_case(self, mode):
        launcher = Path(__file__).resolve().parents[1]/'scripts/start-haptest-viewer.js'
        with tempfile.TemporaryDirectory(prefix='haptest-recovery-') as folder:
            root = Path(folder)
            fixture = root/'fixture.cjs'
            fixture.write_text(FIXTURE, encoding='utf-8')
            env = dict(os.environ, HAPTEST_RECOVERY_CASE=mode)
            result = subprocess.run(['node', '-r', str(fixture), str(launcher),
                                     str(root/'output'), '7799', 'fixture'],
                                    env=env, capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_transport_failure_reconnects_only_snapshot_once(self):
        self.run_case('transport')

    def test_persistent_transport_failure_is_not_hidden(self):
        self.run_case('persistent')

    def test_layout_error_is_not_retried(self):
        self.run_case('layout')

    def test_recovery_never_reinstalls_hap(self):
        self.run_case('install')
