import io
import random
import unittest

import pikepdf
import pymupdf

from main import CompressionError, compress_pdf


class CompressionTests(unittest.TestCase):
    @staticmethod
    def synthetic_pdf():
        rng = random.Random(42)
        width, height = 640, 420
        pixels = bytes(rng.randrange(256) for _ in range(width * height * 3))
        pix = pymupdf.Pixmap(pymupdf.csRGB, width, height, pixels, 0)
        jpeg = pix.tobytes("jpeg", jpg_quality=84)
        doc = pymupdf.open()
        for page_number in range(5):
            page = doc.new_page(width=595, height=842)
            page.insert_text((55, 58), f"Synthetic identity document — page {page_number + 1}", fontsize=15)
            page.draw_rect(pymupdf.Rect(50, 80, 545, 150), color=(0.1, 0.2, 0.3), width=1.5)
            page.insert_image(pymupdf.Rect(60, 170, 535, 780), stream=jpeg)
        source = doc.tobytes(garbage=0, deflate=False)
        doc.close()
        return source, jpeg

    @staticmethod
    def rendered_pages(data):
        doc = pymupdf.open(stream=data, filetype="pdf")
        result = [page.get_pixmap(matrix=pymupdf.Matrix(0.5, 0.5), alpha=False).samples for page in doc]
        doc.close()
        return result

    def test_visual_render_is_pixel_identical_and_size_reduces(self):
        source, _ = self.synthetic_pdf()
        result, stats = compress_pdf(source)
        self.assertLess(len(result), len(source))
        self.assertGreater(stats["saved"], 0)
        self.assertEqual(self.rendered_pages(source), self.rendered_pages(result))

    def test_jpeg_image_stream_is_preserved_without_reencoding(self):
        source, original_jpeg = self.synthetic_pdf()
        result, _ = compress_pdf(source)
        doc = pymupdf.open(stream=result, filetype="pdf")
        image_streams = []
        for page in doc:
            for item in page.get_images(full=True):
                extracted = doc.extract_image(item[0])
                if extracted["ext"] in {"jpg", "jpeg"}:
                    image_streams.append(extracted["image"])
        doc.close()
        self.assertTrue(image_streams)
        self.assertTrue(all(stream == original_jpeg for stream in image_streams))

    def test_five_megabyte_redundant_pdf_can_fall_below_two_megabytes_losslessly(self):
        doc = pymupdf.open()
        page = doc.new_page()
        page.insert_text((72, 72), "Synthetic document with redundant uncompressed data")
        payload_xref = doc.get_new_xref()
        doc.update_object(payload_xref, "<<>>")
        doc.update_stream(payload_xref, b"R" * (5 * 1024 * 1024), compress=False)
        doc.xref_set_key(doc.pdf_catalog(), "SyntheticTestPayload", f"{payload_xref} 0 R")
        source = doc.tobytes(garbage=0, deflate=False)
        doc.close()

        result, stats = compress_pdf(source)
        self.assertGreater(len(source), 5 * 1024 * 1024)
        self.assertLess(len(result), 2 * 1024 * 1024)
        self.assertEqual(self.rendered_pages(source), self.rendered_pages(result))
        self.assertGreater(stats["saved"], 5 * 1024 * 1024 - 10 * 1024)

    def test_quality_mode_reencodes_large_photo_to_requested_target(self):
        width = height = 1680
        pixels = random.Random(987).randbytes(width * height * 3)
        pix = pymupdf.Pixmap(pymupdf.csRGB, width, height, pixels, 0)
        jpeg = pix.tobytes("jpeg", jpg_quality=95)
        source_doc = pymupdf.open()
        page = source_doc.new_page(width=600, height=800)
        page.insert_image(page.rect, stream=jpeg)
        source = source_doc.tobytes(garbage=0, deflate=False)
        source_doc.close()

        target = round(1.9 * 1_000_000)
        result, stats = compress_pdf(source, target_bytes=target, allow_image_recompression=True)
        self.assertGreater(len(source), 5 * 1024 * 1024)
        self.assertLessEqual(len(result), target)
        self.assertEqual(stats["target_met"], 1)
        self.assertEqual(stats["images"], 1)
        self.assertGreater(stats["quality"], 0)
        doc = pymupdf.open(stream=result, filetype="pdf")
        self.assertEqual(len(doc), 1)
        self.assertTrue(doc[0].get_images(full=True))
        doc.close()

    def test_already_compressed_large_photo_is_never_reencoded(self):
        width = height = 1800
        pixels = random.Random(123).randbytes(width * height * 3)
        pix = pymupdf.Pixmap(pymupdf.csRGB, width, height, pixels, 0)
        jpeg = pix.tobytes("jpeg", jpg_quality=95)
        doc = pymupdf.open()
        page = doc.new_page(width=600, height=800)
        page.insert_image(page.rect, stream=jpeg)
        source = doc.tobytes(garbage=0, deflate=False)
        doc.close()

        result, _ = compress_pdf(source)
        self.assertGreater(len(source), 5 * 1024 * 1024)
        optimized = pymupdf.open(stream=result, filetype="pdf")
        image_xref = optimized[0].get_images(full=True)[0][0]
        self.assertEqual(optimized.extract_image(image_xref)["image"], jpeg)
        optimized.close()

    def test_invalid_input_is_rejected(self):
        with self.assertRaises(CompressionError):
            compress_pdf(b"not a PDF")

    def test_password_protected_pdf_is_rejected(self):
        source_doc = pymupdf.open()
        source_doc.new_page()
        source = source_doc.tobytes()
        source_doc.close()
        pdf = pikepdf.Pdf.open(io.BytesIO(source))
        encrypted = io.BytesIO()
        pdf.save(encrypted, encryption=pikepdf.Encryption(user="secret", owner="owner"))
        pdf.close()
        with self.assertRaisesRegex(CompressionError, "защищён паролем"):
            compress_pdf(encrypted.getvalue())

    def test_signed_pdf_is_rejected_before_rewriting(self):
        pdf = pikepdf.Pdf.new()
        signature = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name("/Sig")))
        pdf.Root["/SyntheticSignature"] = signature
        source = io.BytesIO()
        pdf.save(source)
        pdf.close()
        with self.assertRaisesRegex(CompressionError, "цифровая подпись"):
            compress_pdf(source.getvalue())

    def test_empty_document_is_not_returned_larger(self):
        doc = pymupdf.open()
        doc.new_page()
        source = doc.tobytes()
        doc.close()
        result, stats = compress_pdf(source)
        self.assertLessEqual(len(result), len(source))
        self.assertEqual(stats["result"], len(result))


if __name__ == "__main__":
    unittest.main()
