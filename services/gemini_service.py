import logging
import mimetypes
from pathlib import Path
import time
from typing import Sequence

import httpx
from google import genai
from google.genai import errors, types

from database import ChatMessage


DEFAULT_MODEL = "gemini-4-hydrogen"
CONTEXT_MESSAGE_LIMIT = 20
MAX_CONTEXT_IMAGE_BYTES = 20 * 1024 * 1024
MAX_OUTPUT_TOKENS = 4096
MAX_SERVER_ERROR_RETRIES = 2
SYSTEM_INSTRUCTION = (
    "You are Vision AI, a helpful multimodal assistant. Answer clearly and accurately. "
    "When the user shares an image, describe relevant visual details and answer their "
    "question about it. Be explicit when text or details in an image are uncertain."
)


class GeminiServiceError(Exception):
    def __init__(self, message: str, status_code: int = 502):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


class GeminiService:
    def __init__(self, api_key: str | None, model: str = DEFAULT_MODEL):
        self.model = model
        self.client = genai.Client(api_key=api_key) if api_key else None

    @property
    def configured(self) -> bool:
        return self.client is not None

    def generate(self, messages: Sequence[ChatMessage], private_upload_dir: Path, legacy_upload_dir: Path) -> str:
        if self.client is None:
            raise GeminiServiceError(
                "AI is not configured. Add your Gemini API key in the server's .env file.",
                status_code=503,
            )

        contents: list[types.Content] = []
        recent_messages = list(messages[-CONTEXT_MESSAGE_LIMIT:])
        available_image_bytes = MAX_CONTEXT_IMAGE_BYTES
        image_paths: dict[int, Path] = {}
        for index in range(len(recent_messages) - 1, -1, -1):
            message = recent_messages[index]
            if not message.image:
                continue
            image_path = self._resolve_image_path(
                message.image,
                private_upload_dir,
                legacy_upload_dir,
            )
            if image_path is None:
                logging.warning("A saved image in conversation context is missing or invalid.")
                continue
            image_size = image_path.stat().st_size
            if image_size <= available_image_bytes:
                image_paths[index] = image_path
                available_image_bytes -= image_size
            else:
                logging.info("An older image was omitted to keep the multimodal context within limits.")

        for index, message in enumerate(recent_messages):
            role = "model" if message.role in {"model", "assistant"} else "user"
            parts: list[types.Part] = []
            if message.message:
                parts.append(types.Part.from_text(text=message.message))
            if message.image:
                if not message.message and role == "user":
                    parts.append(
                        types.Part.from_text(
                            text="Describe this image, read visible text, and highlight its important details."
                        )
                    )
                image_path = image_paths.get(index)
                if image_path:
                    mime_type = mimetypes.guess_type(image_path.name)[0] or "image/jpeg"
                    parts.append(
                        types.Part.from_bytes(
                            data=image_path.read_bytes(),
                            mime_type=mime_type,
                        )
                    )
            if not parts:
                continue
            contents.append(types.Content(role=role, parts=parts))

        if not contents or contents[-1].role != "user":
            raise GeminiServiceError("I couldn't find the latest user message to answer.")

        try:
            for attempt in range(MAX_SERVER_ERROR_RETRIES + 1):
                try:
                    response = self.client.models.generate_content(
                        model=self.model,
                        contents=contents,
                        config=types.GenerateContentConfig(
                            system_instruction=SYSTEM_INSTRUCTION,
                            max_output_tokens=MAX_OUTPUT_TOKENS,
                        ),
                    )
                    break
                except errors.APIError as exc:
                    if exc.code < 500 or attempt == MAX_SERVER_ERROR_RETRIES:
                        raise
                    retry_delay = 0.5 * (2**attempt)
                    logging.warning(
                        "Gemini returned HTTP %s; retrying request in %.1f seconds (attempt %s/%s).",
                        exc.code,
                        retry_delay,
                        attempt + 1,
                        MAX_SERVER_ERROR_RETRIES,
                    )
                    time.sleep(retry_delay)
        except errors.APIError as exc:
            raise self._map_api_error(exc) from exc
        except (httpx.TimeoutException, TimeoutError) as exc:
            raise GeminiServiceError(
                "Gemini took too long to respond. Please try again.",
                status_code=504,
            ) from exc
        except httpx.RequestError as exc:
            raise GeminiServiceError(
                "Vision AI couldn't reach Gemini. Check the server's internet connection.",
                status_code=502,
            ) from exc
        except Exception as exc:
            logging.exception("Unexpected Gemini generation failure")
            raise GeminiServiceError(
                "Vision AI couldn't complete that request. Please try again.",
                status_code=502,
            ) from exc

        answer = response.text
        if not answer or not answer.strip():
            raise GeminiServiceError(
                "Gemini returned an empty response. Please try again.",
                status_code=502,
            )
        return answer.strip()

    @staticmethod
    def _resolve_image_path(
        image_ref: str,
        private_upload_dir: Path,
        legacy_upload_dir: Path,
    ) -> Path | None:
        if Path(image_ref).name == image_ref:
            base = private_upload_dir.resolve()
            candidate = (base / image_ref).resolve()
        elif image_ref.startswith("uploads/") and Path(image_ref).name:
            base = legacy_upload_dir.resolve()
            candidate = (base / Path(image_ref).name).resolve()
        else:
            return None

        if candidate.parent != base or not candidate.is_file():
            return None
        return candidate

    @staticmethod
    def _map_api_error(error: errors.APIError) -> GeminiServiceError:
        if error.code in {400, 401, 403}:
            return GeminiServiceError(
                "Gemini rejected the request. Check your API key and configured model.",
                status_code=502,
            )
        if error.code == 429:
            return GeminiServiceError(
                "Gemini's usage quota is currently unavailable. Please wait and try again.",
                status_code=429,
            )
        if error.code >= 500:
            return GeminiServiceError(
                "Gemini is temporarily unavailable. Please try again shortly.",
                status_code=503,
            )
        return GeminiServiceError(
            "Gemini couldn't process that request. Please check the image and try again.",
            status_code=502,
        )
