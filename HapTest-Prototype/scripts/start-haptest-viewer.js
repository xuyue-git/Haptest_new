const fs = require('fs');
const path = require('path');
const { HapTestLogger } = require('../.tools/haptest/node_modules/haptest/lib/utils/logger');
const { startUIViewerServer } = require('../.tools/haptest/node_modules/haptest/lib/ui/ui_viewer_server');
const { Device } = require('../.tools/haptest/node_modules/haptest/lib/device/device');

const [outputDir, portText, connectKey] = process.argv.slice(2);
const port = Number(portText);
if (!outputDir || !path.isAbsolute(outputDir) || !Number.isInteger(port) || port < 1 || port > 65535) {
    throw new Error('Usage: node start-haptest-viewer.js <absolute ASCII output path> <port> [hdc target]');
}
if (!/^[\x20-\x7e]+$/.test(outputDir)) {
    throw new Error('HapTest 0.2.3 cannot transfer screenshots to a non-ASCII output path on Windows.');
}
fs.mkdirSync(outputDir, { recursive: true });
HapTestLogger.configure(path.join(outputDir, 'haptest.log'), 'INFO');
// ponytail: narrow adapter for pinned HapTest 0.2.3; never replay task actions.
const readPage = Device.prototype.getCurrentPage;
Device.prototype.getCurrentPage = async function (hap) {
    try {
        return await readPage.call(this, hap);
    } catch (error) {
        const transport = ['ECONNRESET', 'EPIPE', 'ERR_STREAM_WRITE_AFTER_END'].includes(error.code)
            || /^(?:read )?ECONNRESET\b|^write after end$/.test(error.message || '');
        if (!transport || hap.hapFile || this.options?.coverage) throw error;
        console.warn('[haprepair] Snapshot transport closed; rebuilding driver once:', error.message);
        await this.connect(hap);
        return await readPage.call(this, hap);
    }
};
startUIViewerServer({ outputDir, port, connectKey, version: '0.2.3', logLevel: 'INFO' })
    .catch((error) => { console.error(error); process.exitCode = 1; });
