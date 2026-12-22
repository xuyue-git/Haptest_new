from pathlib import Path
import tempfile
import unittest


class RuntimeTraceTests(unittest.TestCase):
    def test_utf16_inline_coverage_maps_to_original_line_without_manual_hint(self):
        from haprepair.functional import map_coverage
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            script = 'const face="😀";\nfunction save(v) { return v; }\nsave(1);'
            (root/'index.html').write_text('<script>\n'+script+'\n</script>',encoding='utf-8')
            fragment = 'function save(v) { return v; }'
            start = len(script[:script.index(fragment)].encode('utf-16-le'))//2
            coverage = [{'scriptId':'1','url':'http://localhost/','functions':[
                {'functionName':'save','ranges':[{'startOffset':start,'endOffset':start+len(fragment),'count':1}]}]}]
            traces = map_coverage(coverage, {'1':script}, {'/':'index.html'}, root)
            self.assertEqual(len(traces), 1)
            self.assertEqual(traces[0]['line'], 3)
            self.assertEqual(traces[0]['source_fragment'], fragment)
            (root/'index.html').write_text('<script>different</script>',encoding='utf-8')
            self.assertEqual(map_coverage(coverage, {'1':script}, {'/':'index.html'}, root), [])

    def test_unexecuted_or_ambiguous_script_is_not_a_candidate(self):
        from haprepair.functional import map_coverage
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            script = 'function save(v) { return v; }'
            (root/'index.html').write_text(script+'\n'+script,encoding='utf-8')
            coverage = [{'scriptId':'1','url':'http://localhost/','functions':[
                {'functionName':'save','ranges':[{'startOffset':0,'endOffset':len(script),'count':1}]}]}]
            self.assertEqual(map_coverage(coverage, {'1':script}, {'/':'index.html'}, root), [])
            (root/'index.html').write_text(script,encoding='utf-8')
            coverage[0]['functions'][0]['ranges'][0]['count'] = 0
            self.assertEqual(map_coverage(coverage, {'1':script}, {'/':'index.html'}, root), [])


if __name__ == '__main__':
    unittest.main()
