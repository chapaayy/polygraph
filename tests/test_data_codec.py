import unittest
from backend.app.data.codec import prepare,cell,canonical

def schema():
    return {"format":"xlsx-values-v1","date_system":"1900","sheets":[
        {"name":"Sheet","header_row":1,"columns":[{"index":1,"header":{"kind":"blank"}},{"index":3,"header":{"kind":"text","value":"Unknown"}}]}]}

class CodecTests(unittest.TestCase):
    def test_lossless_values(self):
        rows=[(1,2,[{"kind":"text","value":"000123 "},{"kind":"number","value":"1.1200000000000001"}]),
              (1,4,[{"kind":"missing"},{"kind":"formula","expression":"=1+1","cached":{"kind":"number","value":"2"}}])]
        p=prepare(schema(),rows)
        self.assertEqual(p.rows[0][2],canonical(rows[0][2]))
        self.assertEqual(p.rows[1][1],4)
        self.assertNotEqual(canonical({"kind":"missing"}),canonical({"kind":"blank"}))
        self.assertNotEqual(canonical({"kind":"text","value":"0"}),canonical({"kind":"number","value":"0"}))

    def test_invalid_input_rejected(self):
        for v in ({"kind":"number","value":"NaN"},{"kind":"text","value":b"binary"},
                  {"kind":"formula","expression":"=1","cached":{"kind":"formula","expression":"=2"}},
                  {"kind":"blank","binary":"abc"},{"kind":"boolean","value":1}):
            with self.subTest(v=v),self.assertRaises(ValueError): cell(v)
        with self.assertRaises(ValueError): prepare(schema(),[(1,1,[{"kind":"blank"}]*2)])
        with self.assertRaises(ValueError): prepare(schema(),[(1,2,[{"kind":"blank"}])])
        with self.assertRaises(ValueError): prepare(schema(),[(1,3,[{"kind":"blank"}]*2),(1,2,[{"kind":"blank"}]*2)])
        with self.assertRaises(ValueError): cell({"kind":"text","value":"a"*65537})

    def test_bounds_checked_before_large_canonicalization(self):
        oversized=schema()
        oversized["sheets"][0]["columns"]=[{"index":i+1,"header":{"kind":"text","value":"x"*65536}} for i in range(5)]
        with self.assertRaisesRegex(ValueError,"layout byte limit"): prepare(oversized,[])
        bounded=schema()
        bounded["sheets"][0]["columns"]=[{"index":i+1,"header":{"kind":"blank"}} for i in range(5)]
        with self.assertRaisesRegex(ValueError,"logical byte limit"):
            prepare(bounded,[(1,2,[{"kind":"text","value":"x"*65536}]*5)])
