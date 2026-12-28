"""
Google Gemini API integration service for Mana Rythu Mitra crop disease detection.

Uses the official Google Gen AI Python SDK (`google-genai`) and reads
`GEMINI_API_KEY` strictly from environment variables.
"""

from __future__ import annotations

import json
import logging
import os
import re
from typing import Any, Dict, List, Optional

from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

# Currently supported stable multimodal Gemini model (optional override via GEMINI_MODEL env var)
# Selected for reliable low-latency image analysis well within Gunicorn's 30s default timeout on Render
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
REQUEST_TIMEOUT_MS = 25000
MAX_IMAGE_BYTES = 5 * 1024 * 1024

ALLOWED_MIME_TYPES = {
    "image/jpeg",
    "image/png",
    "image/webp",
}

EXTENSION_TO_MIME = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}

# Mirrors SUPPORTED_LANGUAGES in farmers/views.py
SUPPORTED_LANGUAGES_MAP: Dict[str, str] = {
    "Telugu": "Telugu (తెలుగు)",
    "English": "English",
    "Hindi": "Hindi (हिन्दी)",
    "Kannada": "Kannada (ಕನ್ನಡ)",
    "Tamil": "Tamil (தமிழ்)",
    "Marathi": "Marathi (मराठी)",
    "Malayalam": "Malayalam (മലയാളം)",
    "Gujarati": "Gujarati (ગુજરાતી)",
    "Odia": "Odia (ଓଡ଼ିଆ)",
}

# Predictable labels used both when formatting for storage and parsing for UI display
SECTION_LABELS: Dict[str, str] = {
    "image_clarity": "Image Clarity",
    "visible_symptoms": "Visible Symptoms",
    "explanation": "Simple Explanation",
    "possible_causes": "Possible Causes",
    "preventive_measures": "Safe Preventive Measures",
    "recommended_next_steps": "Recommended Next Steps",
    "uncertainty_note": "Uncertainty & Preliminary Notice",
}

# Localized fallback messages (no raw exceptions or secrets exposed)
_MESSAGES: Dict[str, Dict[str, str]] = {
    "English": {
        "missing_key": (
            "Crop disease analysis is not configured right now. "
            "Your photo has been saved safely. Please contact the administrator to configure the Gemini API key."
        ),
        "invalid_image": (
            "The uploaded image could not be processed. "
            "Please upload a clear JPG, JPEG, PNG, or WEBP crop photo under 5 MB."
        ),
        "rate_limited": (
            "The analysis service is temporarily busy. "
            "Please wait a minute and try analyzing your photo again."
        ),
        "auth_error": (
            "The analysis service could not be authenticated right now. "
            "Please contact the administrator to check the Gemini API configuration."
        ),
        "api_error": (
            "We could not complete the image analysis right now due to a service error. "
            "Your photo has been saved safely. Please try again later."
        ),
        "network_error": (
            "Unable to reach the analysis service due to a network or timeout issue. "
            "Please check your connection and try again."
        ),
        "empty_response": (
            "The analysis service returned an empty result for this photo. "
            "Please upload a clearer, well-lit close-up photo of the affected crop or leaf and try again."
        ),
        "malformed_response": (
            "The analysis result could not be read properly. "
            "Please try analyzing the photo again."
        ),
        "unexpected_error": (
            "Something went wrong while analyzing your crop photo. "
            "Your photo has been saved safely. Please try again later."
        ),
        "cannot_identify_title": "Unable to Identify Reliably",
        "image_clear_yes": "Clear enough for preliminary visual review.",
        "image_clear_no": "Not clear enough for reliable visual review. Please retake a clear, well-lit close-up photo.",
        "not_recognizable_crop": "No recognizable crop, leaf, or clear plant symptom was detected in the image.",
        "default_uncertainty": (
            "This AI result is preliminary guidance based only on the uploaded photo and is NOT a confirmed "
            "laboratory diagnosis. Please consult your local agriculture officer or a qualified agronomist "
            "before taking any field treatment decision."
        ),
    },
    "Telugu": {
        "missing_key": (
            "పంట వ్యాధి విశ్లేషణ సేవ ప్రస్తుతం కాన్ఫిగర్ చేయబడలేదు. "
            "మీ ఫోటో సురక్షితంగా భద్రపరచబడింది. దయచేసి నిర్వాహకులను (Admin) Gemini API కీని సెటప్ చేయమని అడగండి."
        ),
        "invalid_image": (
            "అప్‌లోడ్ చేసిన ఫోటోను ప్రాసెస్ చేయడం సాధ్యం కాలేదు. "
            "దయచేసి 5 MB లోపు ఉన్న స్పష్టమైన JPG, JPEG, PNG లేదా WEBP పంట ఫోటోను అప్‌లోడ్ చేయండి."
        ),
        "rate_limited": (
            "విశ్లేషణ సేవ ప్రస్తుతం బిజీగా ఉంది. "
            "దయచేసి ఒక నిమిషం ఆగి మళ్లీ ప్రయత్నించండి."
        ),
        "auth_error": (
            "విశ్లేషణ సేవను ప్రస్తుతం ధృవీకరించడం సాధ్యం కాలేదు. "
            "దయచేసి నిర్వాహకులను Gemini API కాన్ఫిగరేషన్‌ను తనిఖీ చేయమని అడగండి."
        ),
        "api_error": (
            "సేవా సమస్య కారణంగా ప్రస్తుతం ఫోటో విశ్లేషణ పూర్తి కాలేదు. "
            "మీ ఫోటో సురక్షితంగా భద్రపరచబడింది. దయచేసి కొంత సమయం తర్వాత మళ్లీ ప్రయత్నించండి."
        ),
        "network_error": (
            "నెట్‌వర్క్ లేదా టైమ్‌అవుట్ సమస్య వల్ల విశ్లేషణ సేవను సంప్రదించలేకపోయాము. "
            "దయచేసి మీ ఇంటర్నెట్ కనెక్షన్ తనిఖీ చేసి మళ్లీ ప్రయత్నించండి."
        ),
        "empty_response": (
            "ఈ ఫోటోకు విశ్లేషణ సేవ నుండి సమాధానం రాలేదు. "
            "దయచేసి మంచి వెలుతురులో వ్యాధి లక్షణాలు కనిపించే ఆకు లేదా మొక్క ఫోటోను దగ్గరగా తీసి మళ్లీ అప్‌లోడ్ చేయండి."
        ),
        "malformed_response": (
            "విశ్లేషణ ఫలితాన్ని సరిగ్గా చదవడం సాధ్యం కాలేదు. "
            "దయచేసి మళ్లీ ప్రయత్నించండి."
        ),
        "unexpected_error": (
            "మీ పంట ఫోటోను విశ్లేషించేటప్పుడు సమస్య ఏర్పడింది. "
            "మీ ఫోటో సురక్షితంగా భద్రపరచబడింది. దయచేసి తర్వాత మళ్లీ ప్రయత్నించండి."
        ),
        "cannot_identify_title": "ఖచ్చితంగా గుర్తించలేకపోయాము",
        "image_clear_yes": "ప్రాథమిక పరిశీలనకు ఫోటో తగినంత స్పష్టంగా ఉంది.",
        "image_clear_no": "నమ్మకమైన పరిశీలనకు ఫోటో తగినంత స్పష్టంగా లేదు. దయచేసి వెలుతురులో స్పష్టమైన ఫోటో మళ్లీ తీయండి.",
        "not_recognizable_crop": "ఈ ఫోటోలో గుర్తించదగిన పంట, ఆకు లేదా స్పష్టమైన లక్షణాలు కనిపించలేదు.",
        "default_uncertainty": (
            "ఈ AI ఫలితం కేవలం ఫోటో ఆధారిత ప్రాథమిక సూచన మాత్రమే. ఇది ప్రయోగశాల (Lab) ద్వారా నిర్ధారించబడిన వ్యాధి కాదు. "
            "ఏదైనా మందులు లేదా చికిత్స ప్రారంభించే ముందు దయచేసి మీ స్థానిక వ్యవసాయ అధికారి లేదా శాస్త్రవేత్తను సంప్రదించండి."
        ),
    },
    "Hindi": {
        "missing_key": (
            "फसल रोग विश्लेषण सेवा अभी कॉन्फ़िगर नहीं है। "
            "आपकी फोटो सुरक्षित रूप से सहेजी गई है। कृपया व्यवस्थापक से Gemini API कुंजी सेट करने के लिए कहें।"
        ),
        "invalid_image": (
            "अपलोड की गई फोटो को प्रोसेस नहीं किया जा सका। "
            "कृपया 5 MB से कम की स्पष्ट JPG, JPEG, PNG या WEBP फसल फोटो अपलोड करें।"
        ),
        "rate_limited": (
            "विश्लेषण सेवा अभी व्यस्त है। "
            "कृपया एक मिनट प्रतीक्षा करें और फिर से प्रयास करें।"
        ),
        "auth_error": (
            "विश्लेषण सेवा अभी प्रमाणित नहीं हो सकी। "
            "कृपया व्यवस्थापक से Gemini API कॉन्फ़िगरेशन की जांच करने के लिए कहें।"
        ),
        "api_error": (
            "सेवा समस्या के कारण अभी फोटो का विश्लेषण पूरा नहीं हो सका। "
            "आपकी फोटो सुरक्षित रूप से सहेजी गई है। कृपया बाद में पुनः प्रयास करें।"
        ),
        "network_error": (
            "नेटवर्क या टाइमआउट समस्या के कारण विश्लेषण सेवा से संपर्क नहीं हो सका। "
            "कृपया अपना कनेक्शन जांचें और फिर से प्रयास करें।"
        ),
        "empty_response": (
            "इस फोटो के लिए विश्लेषण सेवा से कोई परिणाम नहीं मिला। "
            "कृपया अच्छी रोशनी में प्रभावित पत्ती या पौधे की स्पष्ट फोटो लेकर फिर से अपलोड करें।"
        ),
        "malformed_response": (
            "विश्लेषण परिणाम को सही से पढ़ा नहीं जा सका। "
            "कृपया फिर से प्रयास करें।"
        ),
        "unexpected_error": (
            "आपकी फसल फोटो का विश्लेषण करते समय कोई समस्या आई। "
            "आपकी फोटो सुरक्षित रूप से सहेजी गई है। कृपया बाद में पुनः प्रयास करें।"
        ),
        "cannot_identify_title": "विश्वसनीय रूप से पहचान नहीं हो सकी",
        "image_clear_yes": "प्रारंभिक दृश्य जांच के लिए फोटो पर्याप्त स्पष्ट है।",
        "image_clear_no": "विश्वसनीय जांच के लिए फोटो पर्याप्त स्पष्ट नहीं है। कृपया अच्छी रोशनी में स्पष्ट फोटो दोबारा लें।",
        "not_recognizable_crop": "इस फोटो में पहचानने योग्य फसल, पत्ती या स्पष्ट लक्षण नहीं दिखे।",
        "default_uncertainty": (
            "यह AI परिणाम केवल फोटो के आधार पर प्रारंभिक जानकारी है और यह प्रयोगशाला (Lab) द्वारा प्रमाणित निदान नहीं है। "
            "कोई भी उपचार करने से पहले कृपया अपने स्थानीय कृषि अधिकारी या विशेषज्ञ से सलाह लें।"
        ),
    },
}


class CropAnalysisSchema(BaseModel):
    """Structured JSON schema requested from Gemini."""

    is_image_clear: bool = Field(
        description="True only if the photo is sharp, well-lit, and close enough for preliminary visual review."
    )
    is_recognizable_crop: bool = Field(
        description="True only if the photo clearly shows a recognizable crop, plant, leaf, stem, or fruit."
    )
    can_identify: bool = Field(
        description="True only if visible evidence reasonably supports naming a possible condition or healthy appearance."
    )
    possible_issue: str = Field(
        description=(
            "Short farmer-friendly name of the possible disease, pest issue, nutrient stress, or healthy status. "
            "If evidence is insufficient or no recognizable crop is shown, explicitly state that it cannot be identified reliably."
        )
    )
    visible_symptoms: List[str] = Field(
        default_factory=list,
        description="Only symptoms actually visible in the image. Leave empty if none are clearly visible or not a crop."
    )
    explanation: str = Field(
        description="Simple, farmer-friendly explanation avoiding unnecessary technical jargon, based strictly on visible evidence."
    )
    possible_causes: List[str] = Field(
        default_factory=list,
        description="Possible causes supported by visible evidence only. Do not invent causes if evidence is insufficient."
    )
    preventive_measures: List[str] = Field(
        default_factory=list,
        description="Safe, preventive, non-chemical agricultural practices only. No unsupported pesticides, mixtures, dosages, or invented brand names."
    )
    recommended_next_steps: List[str] = Field(
        default_factory=list,
        description="Practical next steps for the farmer, including consulting a local agriculture officer or expert when needed."
    )
    uncertainty_note: str = Field(
        description="Clear note stating this AI analysis is preliminary, not a confirmed laboratory diagnosis, and noting any visual uncertainty."
    )


def _get_message(language: str, key: str) -> str:
    """Return a localized farmer-friendly message, defaulting to English."""
    lang_pack = _MESSAGES.get(language) or _MESSAGES["English"]
    return lang_pack.get(key, _MESSAGES["English"][key])


def _sanitize_for_log(text: str, api_key: Optional[str] = None) -> str:
    """Ensure no API key value can ever leak into server logs."""
    cleaned = str(text or "")
    if api_key:
        cleaned = cleaned.replace(api_key, "[REDACTED]")
    cleaned = re.sub(r"AIza[0-9A-Za-z_\-]{20,}", "[REDACTED]", cleaned)
    return cleaned


def get_gemini_api_key() -> Optional[str]:
    """Read GEMINI_API_KEY from environment safely."""
    raw = os.getenv("GEMINI_API_KEY")
    if not raw:
        return None
    key = raw.strip()
    return key if key else None


def get_gemini_model() -> str:
    """Return the configured Gemini model name."""
    raw = os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL)
    model = (raw or "").strip()
    return model or DEFAULT_GEMINI_MODEL


def is_gemini_configured() -> bool:
    """Return True if a non-empty GEMINI_API_KEY is available in the environment."""
    return get_gemini_api_key() is not None


def normalize_language(language: Optional[str]) -> str:
    """Normalize language name against supported app languages."""
    if not language:
        return "English"
    cleaned = language.strip()
    for lang_name in SUPPORTED_LANGUAGES_MAP:
        if cleaned.lower() == lang_name.lower():
            return lang_name
    return "English"


def normalize_mime_type(mime_type: Optional[str]) -> Optional[str]:
    """Normalize image MIME type and verify it is allowed."""
    if not mime_type:
        return None
    cleaned = mime_type.split(";")[0].strip().lower()
    if cleaned == "image/jpg":
        cleaned = "image/jpeg"
    if cleaned in ALLOWED_MIME_TYPES:
        return cleaned
    return None


def resolve_mime_type(filename: Optional[str] = None, content_type: Optional[str] = None) -> Optional[str]:
    """
    Determine a valid MIME type from uploaded content_type and/or filename extension.
    Returns None if format is unsupported.
    """
    normalized = normalize_mime_type(content_type)
    if normalized:
        return normalized
    if filename:
        lower = filename.lower()
        for ext, mime in EXTENSION_TO_MIME.items():
            if lower.endswith(ext):
                return mime
    return None


def _build_prompt(crop_name: Optional[str], language: str) -> str:
    """Build the grounded, safety-compliant agricultural analysis prompt."""
    lang_display = SUPPORTED_LANGUAGES_MAP.get(language, language)
    crop_context = (
        f"The farmer selected the crop name: {crop_name.strip()}."
        if crop_name and crop_name.strip()
        else "No crop name was selected by the farmer."
    )

    return f"""You are a careful agricultural assistant inside the Mana Rythu Mitra farmer support app.

Examine ONLY the uploaded image and follow these rules strictly:
1. Context: {crop_context}
   - If the image clearly does not match the selected crop, mention that gently instead of forcing a match.
2. Language: Write ALL text field values in {lang_display}.
   - Use simple, clear, everyday words that farmers can easily understand.
   - Avoid unnecessary scientific or technical jargon.
3. Evidence & Honesty:
   - Report only what is actually visible in the image.
   - If the image does NOT show a recognizable crop, plant, leaf, stem, or fruit, OR if it is too blurry, dark, distant, or obstructed for reliable analysis:
     * Set `is_recognizable_crop` and/or `is_image_clear` accordingly.
     * Set `can_identify` to `false`.
     * Clearly state in `possible_issue` (in {lang_display}) that the issue cannot be identified reliably from this image.
     * Leave `visible_symptoms` and `possible_causes` empty or strictly note lack of visible evidence.
     * Do NOT guess or invent a disease name, symptoms, or causes.
   - Do NOT mention any fake confidence percentage or numeric score anywhere in the text.
4. Safe Agricultural Recommendations:
   - Prefer preventive, cultural, sanitation, spacing, airflow, irrigation, and non-chemical practices.
   - Do NOT recommend unsupported pesticides, chemical mixtures, or dosage instructions.
   - Never invent product/brand names or claim any treatment is officially approved.
   - If chemical treatment might ever be necessary, advise the farmer to consult a local agriculture officer (or Krishi Vigyan Kendra / qualified agricultural expert) for crop-specific guidance.
5. Preliminary Notice:
   - Always include a clear `uncertainty_note` in {lang_display} stating that this AI analysis is preliminary and is NOT a confirmed laboratory diagnosis.
"""


def _strip_json_fences(text: str) -> str:
    """Remove accidental markdown code fences around JSON text."""
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```(?:json)?\s*", "", stripped, flags=re.IGNORECASE)
        stripped = re.sub(r"\s*```$", "", stripped)
    return stripped.strip()


def _clean_text_list(items: Any) -> List[str]:
    """Normalize a list of strings from parsed JSON output."""
    if not isinstance(items, list):
        return []
    result: List[str] = []
    for item in items:
        text = str(item).strip()
        if text:
            result.append(text)
    return result


def format_analysis_for_storage(analysis: Dict[str, Any], language: str) -> str:
    """
    Format structured Gemini analysis into readable plain text for storage in
    `CropDiseaseReport.explanation` (clean in both Django Admin and templates).
    """
    lines: List[str] = []

    is_clear = analysis.get("is_image_clear", False)
    is_crop = analysis.get("is_recognizable_crop", False)

    if not is_crop:
        clarity_text = _get_message(language, "not_recognizable_crop")
    elif not is_clear:
        clarity_text = _get_message(language, "image_clear_no")
    else:
        clarity_text = _get_message(language, "image_clear_yes")

    lines.append(f"{SECTION_LABELS['image_clarity']}:")
    lines.append(clarity_text)
    lines.append("")

    symptoms = analysis.get("visible_symptoms") or []
    if symptoms:
        lines.append(f"{SECTION_LABELS['visible_symptoms']}:")
        for s in symptoms:
            lines.append(f"- {s}")
        lines.append("")

    explanation_text = (analysis.get("explanation") or "").strip()
    if explanation_text:
        lines.append(f"{SECTION_LABELS['explanation']}:")
        lines.append(explanation_text)
        lines.append("")

    causes = analysis.get("possible_causes") or []
    if causes:
        lines.append(f"{SECTION_LABELS['possible_causes']}:")
        for c in causes:
            lines.append(f"- {c}")
        lines.append("")

    preventive = analysis.get("preventive_measures") or []
    if preventive:
        lines.append(f"{SECTION_LABELS['preventive_measures']}:")
        for p in preventive:
            lines.append(f"- {p}")
        lines.append("")

    next_steps = analysis.get("recommended_next_steps") or []
    if next_steps:
        lines.append(f"{SECTION_LABELS['recommended_next_steps']}:")
        for step in next_steps:
            lines.append(f"- {step}")
        lines.append("")

    uncertainty = (analysis.get("uncertainty_note") or "").strip() or _get_message(language, "default_uncertainty")
    lines.append(f"{SECTION_LABELS['uncertainty_note']}:")
    lines.append(uncertainty)

    return "\n".join(lines).strip()


def parse_report_explanation(explanation: Optional[str]) -> Dict[str, Any]:
    """
    Parse a stored `CropDiseaseReport.explanation` into structured sections
    for readable display on `disease_report_detail.html`.
    Falls back cleanly to raw text for legacy or failed reports.
    """
    if not explanation or not explanation.strip():
        return {"is_structured": False, "raw_text": ""}

    header_to_key = {f"{label}:": key for key, label in SECTION_LABELS.items()}
    sections: Dict[str, Any] = {}
    current_key: Optional[str] = None
    found_any_header = False

    for raw_line in explanation.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line in header_to_key:
            current_key = header_to_key[line]
            found_any_header = True
            sections.setdefault(current_key, [])
            continue
        if current_key is not None:
            sections[current_key].append(line)

    if not found_any_header:
        return {"is_structured": False, "raw_text": explanation.strip()}

    def _as_text(key: str) -> str:
        return " ".join(sections.get(key, [])).strip()

    def _as_list(key: str) -> List[str]:
        items: List[str] = []
        for entry in sections.get(key, []):
            cleaned = re.sub(r"^[-*•]\s*", "", entry).strip()
            if cleaned:
                items.append(cleaned)
        return items

    clear_texts = {pack["image_clear_yes"] for pack in _MESSAGES.values()}
    unclear_texts = {
        pack["image_clear_no"] for pack in _MESSAGES.values()
    } | {
        pack["not_recognizable_crop"] for pack in _MESSAGES.values()
    }
    clarity_text = _as_text("image_clarity")
    if clarity_text in unclear_texts:
        clarity_status = "unclear"
    elif clarity_text in clear_texts:
        clarity_status = "clear"
    else:
        clarity_status = "unknown"

    return {
        "is_structured": True,
        "image_clarity": clarity_text,
        "clarity_status": clarity_status,
        "visible_symptoms": _as_list("visible_symptoms"),
        "explanation": _as_text("explanation"),
        "possible_causes": _as_list("possible_causes"),
        "preventive_measures": _as_list("preventive_measures"),
        "recommended_next_steps": _as_list("recommended_next_steps"),
        "uncertainty_note": _as_text("uncertainty_note"),
        "raw_text": explanation.strip(),
    }


def _failure_result(message: str, *, is_configured: bool = True, status: str = "Failed", error_code: str = "error") -> Dict[str, Any]:
    """Build a predictable failure/unconfigured result dictionary."""
    return {
        "is_configured": is_configured,
        "status": status,
        "can_identify": False,
        "is_image_clear": False,
        "is_recognizable_crop": False,
        "predicted_disease": None,
        "confidence_score": None,  # Never fabricate confidence percentages
        "explanation": message,
        "structured": None,
        "error_code": error_code,
    }


def analyze_crop_image(
    image_bytes: bytes,
    mime_type: str,
    crop_name: Optional[str] = None,
    language: str = "English",
) -> Dict[str, Any]:
    """
    Analyze uploaded crop image bytes using Google Gemini API.

    Args:
        image_bytes: Raw bytes of the uploaded image (read via Django FileField).
        mime_type: MIME type of the image (e.g. 'image/jpeg', 'image/png', 'image/webp').
        crop_name: Optional selected crop name for context.
        language: Preferred farmer language (e.g. 'Telugu', 'English', 'Hindi', etc.).

    Returns:
        Predictable dictionary containing:
            - is_configured (bool)
            - status (str): 'Completed', 'Pending', or 'Failed'
            - can_identify (bool)
            - is_image_clear (bool)
            - is_recognizable_crop (bool)
            - predicted_disease (str or None)
            - confidence_score (None) — intentionally never fabricated
            - explanation (str)
            - structured (dict or None)
            - error_code (str or None)
    """
    selected_language = normalize_language(language)

    # 1. Check API key configuration first
    api_key = get_gemini_api_key()
    if not api_key:
        logger.warning("Gemini API call skipped: GEMINI_API_KEY is not configured.")
        return _failure_result(
            _get_message(selected_language, "missing_key"),
            is_configured=False,
            status="Pending",
            error_code="missing_api_key",
        )

    # 2. Validate image input bytes and MIME type
    normalized_mime = normalize_mime_type(mime_type)
    if (
        not isinstance(image_bytes, (bytes, bytearray))
        or len(image_bytes) == 0
        or len(image_bytes) > MAX_IMAGE_BYTES
        or not normalized_mime
    ):
        logger.warning(
            "Invalid image input passed to Gemini service (mime=%s, size=%s).",
            mime_type,
            len(image_bytes) if isinstance(image_bytes, (bytes, bytearray)) else "invalid",
        )
        return _failure_result(
            _get_message(selected_language, "invalid_image"),
            is_configured=True,
            status="Failed",
            error_code="invalid_image",
        )

    model_name = get_gemini_model()
    prompt = _build_prompt(crop_name=crop_name, language=selected_language)

    try:
        client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(timeout=REQUEST_TIMEOUT_MS),
        )

        image_part = types.Part.from_bytes(
            data=bytes(image_bytes),
            mime_type=normalized_mime,
        )

        response = client.models.generate_content(
            model=model_name,
            contents=[image_part, prompt],
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=CropAnalysisSchema,
                temperature=0.2,
            ),
        )
    except genai_errors.ClientError as err:
        status_code = getattr(err, "code", None)
        logger.error(
            "Gemini ClientError (model=%s, code=%s): %s",
            model_name,
            status_code,
            _sanitize_for_log(err, api_key),
        )
        if status_code == 429:
            return _failure_result(_get_message(selected_language, "rate_limited"), error_code="rate_limited")
        if status_code in (401, 403):
            return _failure_result(_get_message(selected_language, "auth_error"), error_code="auth_error")
        return _failure_result(_get_message(selected_language, "api_error"), error_code="api_error")
    except genai_errors.ServerError as err:
        status_code = getattr(err, "code", None)
        logger.error(
            "Gemini ServerError (model=%s, code=%s): %s",
            model_name,
            status_code,
            _sanitize_for_log(err, api_key),
        )
        return _failure_result(_get_message(selected_language, "api_error"), error_code="server_error")
    except genai_errors.APIError as err:
        status_code = getattr(err, "code", None)
        logger.error(
            "Gemini APIError (model=%s, code=%s): %s",
            model_name,
            status_code,
            _sanitize_for_log(err, api_key),
        )
        return _failure_result(_get_message(selected_language, "api_error"), error_code="api_error")
    except (TimeoutError, ConnectionError, OSError) as err:
        logger.error(
            "Network/timeout error calling Gemini (model=%s, type=%s): %s",
            model_name,
            type(err).__name__,
            _sanitize_for_log(err, api_key),
        )
        return _failure_result(_get_message(selected_language, "network_error"), error_code="network_error")
    except Exception as err:
        # Catch httpx/httpcore timeout & transport errors without hard-importing private deps
        err_type = type(err).__name__
        if "Timeout" in err_type or "Connect" in err_type or "Network" in err_type:
            logger.error(
                "Transport error calling Gemini (model=%s, type=%s): %s",
                model_name,
                err_type,
                _sanitize_for_log(err, api_key),
            )
            return _failure_result(_get_message(selected_language, "network_error"), error_code="network_error")

        logger.exception(
            "Unexpected error calling Gemini (model=%s, type=%s)",
            model_name,
            err_type,
        )
        return _failure_result(_get_message(selected_language, "unexpected_error"), error_code="unexpected_error")

    # 3. Validate non-empty response
    response_text = getattr(response, "text", None)
    if not response_text or not str(response_text).strip():
        logger.warning("Gemini returned an empty response (model=%s).", model_name)
        return _failure_result(_get_message(selected_language, "empty_response"), error_code="empty_response")

    # 4. Parse JSON strictly and safely
    try:
        parsed_raw = json.loads(_strip_json_fences(str(response_text)))
        if not isinstance(parsed_raw, dict):
            raise ValueError("Expected JSON object from Gemini response.")
    except (json.JSONDecodeError, ValueError, TypeError) as err:
        logger.warning(
            "Gemini returned invalid JSON (model=%s, error=%s).",
            model_name,
            _sanitize_for_log(err, api_key),
        )
        return _failure_result(_get_message(selected_language, "malformed_response"), error_code="malformed_response")

    is_image_clear = bool(parsed_raw.get("is_image_clear", False))
    is_recognizable_crop = bool(parsed_raw.get("is_recognizable_crop", False))
    can_identify = bool(parsed_raw.get("can_identify", False)) and is_image_clear and is_recognizable_crop

    possible_issue = str(parsed_raw.get("possible_issue") or "").strip()
    if not possible_issue or not can_identify:
        if not possible_issue:
            possible_issue = _get_message(selected_language, "cannot_identify_title")

    structured: Dict[str, Any] = {
        "is_image_clear": is_image_clear,
        "is_recognizable_crop": is_recognizable_crop,
        "can_identify": can_identify,
        "possible_issue": possible_issue[:200],
        "visible_symptoms": _clean_text_list(parsed_raw.get("visible_symptoms")),
        "explanation": str(parsed_raw.get("explanation") or "").strip(),
        "possible_causes": _clean_text_list(parsed_raw.get("possible_causes")),
        "preventive_measures": _clean_text_list(parsed_raw.get("preventive_measures")),
        "recommended_next_steps": _clean_text_list(parsed_raw.get("recommended_next_steps")),
        "uncertainty_note": (
            str(parsed_raw.get("uncertainty_note") or "").strip()
            or _get_message(selected_language, "default_uncertainty")
        ),
    }

    formatted_explanation = format_analysis_for_storage(structured, selected_language)

    return {
        "is_configured": True,
        "status": "Completed",
        "can_identify": can_identify,
        "is_image_clear": is_image_clear,
        "is_recognizable_crop": is_recognizable_crop,
        "predicted_disease": structured["possible_issue"][:200],
        "confidence_score": None,  # Never generate fake confidence percentages
        "explanation": formatted_explanation,
        "structured": structured,
        "error_code": None,
    }
