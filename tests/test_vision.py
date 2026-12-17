import unittest
from vision import extract_image_url, _host_allowed, _parse_vision_json

class VisionTests(unittest.TestCase):
    def test_extract_bazos_rss_image(self):
        raw = '<![CDATA[<img src="https://www.bazos.sk/img/1m/294/198615294.jpg" /> Text]]>'
        self.assertEqual(
            extract_image_url(raw),
            "https://www.bazos.sk/img/1m/294/198615294.jpg"
        )

    def test_allow_bazos_subdomain(self):
        self.assertTrue(_host_allowed("https://www.bazos.cz/pic.jpg"))

    def test_reject_untrusted_host(self):
        self.assertFalse(_host_allowed("https://example.com/pic.jpg"))

    def test_reject_plain_http(self):
        self.assertFalse(_host_allowed("http://www.bazos.sk/pic.jpg"))

    def test_json_response(self):
        result = _parse_vision_json(
            '{"item_type":"camera","brand_model_guess":"Sony A6400",'
            '"visible_condition":"worn","visible_damage":["scratch"],'
            '"visible_accessories":["lens"],"visual_confidence":"medium",'
            '"notes":"One scratch is visible."}'
        )
        self.assertEqual(result["brand_model_guess"], "Sony A6400")
        self.assertEqual(result["visual_confidence"], "medium")
        self.assertEqual(result["visible_damage"], ["scratch"])

    def test_unstructured_response_is_low_confidence(self):
        result = _parse_vision_json("This looks like a camera.")
        self.assertEqual(result["visual_confidence"], "low")
        self.assertEqual(result["brand_model_guess"], "unknown")

if __name__ == "__main__":
    unittest.main()
