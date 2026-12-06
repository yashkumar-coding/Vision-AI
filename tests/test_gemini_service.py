import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from PIL import Image

from database import ChatMessage
from services.gemini_service import GeminiService


class FakeModels:
    def __init__(self):
        self.kwargs = None

    def generate_content(self, **kwargs):
        self.kwargs = kwargs
        return SimpleNamespace(text="Image understood.")


class GeminiServiceTests(unittest.TestCase):
    def test_builds_bounded_multimodal_contents_with_default_image_prompt(self):
        models = FakeModels()
        service = GeminiService.__new__(GeminiService)
        service.client = SimpleNamespace(models=models)
        service.model = "test-vision-model"

        with tempfile.TemporaryDirectory() as directory:
            upload_dir = Path(directory)
            image_name = "a" * 32 + ".png"
            Image.new("RGB", (2, 2), "blue").save(upload_dir / image_name)
            messages = [
                ChatMessage(role="user", message="Remember the color."),
                ChatMessage(role="model", message="I will."),
                ChatMessage(role="user", message=None, image=image_name),
            ]

            response = service.generate(messages, upload_dir, upload_dir / "legacy")

        self.assertEqual(response, "Image understood.")
        self.assertEqual(models.kwargs["model"], "test-vision-model")
        self.assertEqual([item.role for item in models.kwargs["contents"]], ["user", "model", "user"])
        latest_parts = models.kwargs["contents"][-1].parts
        self.assertEqual(latest_parts[0].text, "Describe this image, read visible text, and highlight its important details.")
        self.assertEqual(latest_parts[1].inline_data.mime_type, "image/png")
        self.assertEqual(models.kwargs["config"].system_instruction.startswith("You are Vision AI"), True)


if __name__ == "__main__":
    unittest.main()
