"""Stateless answers from AgriSense catalogs and authenticated user data."""

import re
import unicodedata

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.crop import Crop, FarmerCrop
from app.models.market import Market
from app.models.user import User
from app.schemas.assistant import AssistantChatResponse, AssistantMessageOut, AssistantAction
from app.services import knowledge
from app.services.market_service import latest_per_combo, get_history_bulk, compute_trends

# Catalog names provide English aliases. These cover Hindi and common spellings.
CROP_ALIASES = {
    "wheat": ("गेहूँ", "गेहूं", "gehu", "gehun"),
    "rice": ("धान", "चावल", "dhan"), "maize": ("मक्का", "corn"),
    "chickpea": ("चना", "chana"), "mustard": ("सरसों", "sarson"),
    "potato": ("आलू", "aloo"), "lentil": ("मसूर",), "apple": ("सेब",),
    "cotton": ("कपास",), "jute": ("जूट",), "soybean": ("सोयाबीन",),
    "groundnut": ("मूंगफली", "peanut"), "pigeonpeas": ("अरहर", "तूर", "arhar"),
    "mothbeans": ("मोठ", "मटकी"),
    "blackgram": ("उड़द", "उड़द", "urad"), "mungbean": ("मूंग", "moong"),
    "moong": ("मूंग", "mung"), "watermelon": ("तरबूज",),
    "muskmelon": ("खरबूजा",), "cucumber": ("खीरा",), "banana": ("केला",),
    "mango": ("आम",), "grapes": ("अंगूर",), "orange": ("संतरा",),
    "papaya": ("पपीता",), "pomegranate": ("अनार",), "coffee": ("कॉफी",),
    "coconut": ("नारियल",), "sugarcane": ("गन्ना",),
}


def normalize(value: str) -> str:
    return " ".join(unicodedata.normalize("NFC", value).casefold().split())


def mentions(text: str, *phrases: str) -> bool:
    # Devanagari vowel marks must remain part of their word.
    return any(re.search(r"(?<![\w\u0900-\u097f])" + re.escape(normalize(phrase))
                         + r"(?![\w\u0900-\u097f])", text) for phrase in phrases if phrase)


def answer(db: Session, user: User, message: str, language: str) -> AssistantChatResponse:
    text = normalize(message)
    hindi = language == "hi"

    def pick(en: str, hi: str) -> str:
        return hi if hindi else en

    def reply(content: str, path: str = "/assistant", label: str = "") -> AssistantChatResponse:
        actions = []
        if path != "/assistant":
            actions = [AssistantAction(path=path, label=label or pick("Open feature", "पृष्ठ खोलें"))]
        return AssistantChatResponse(reply=AssistantMessageOut(role="assistant", content=content, actions=actions))

    help_text = pick(
        "I can help with AgriSense, crops, crop health, fertilizers, seasons and recorded mandi prices. Try ‘wheat price’, ‘diseases of rice’, or ‘my crops’.",
        "मैं AgriSense, फसल, रोग, खाद, मौसम की खेती और दर्ज मंडी भाव में मदद कर सकता हूँ। ‘गेहूँ का भाव’, ‘धान के रोग’ या ‘मेरी फसलें’ पूछें।",
    )
    if mentions(text, "hello", "hi", "namaste", "नमस्ते", "help", "capabilities", "मदद", "agrisense"):
        return reply(help_text)

    # Navigation handlers never invoke the feature's external integrations.
    navigation = [
        (("add a crop", "add crop", "add my crop", "फसल जोड़ें", "फसल कैसे जोड़ें"), "/crops",
         "Open My Crops, choose Add crop, then select the crop and enter your planting details.", "मेरी फसलें खोलें, फसल जोड़ें चुनें और बुवाई का विवरण भरें।"),
        (("weather", "rain", "forecast", "मौसम", "बारिश"), "/weather",
         "Open Weather and select your location to view the forecast and its source.", "पूर्वानुमान और उसका स्रोत देखने के लिए मौसम पृष्ठ पर अपना स्थान चुनें।"),
        (("marketplace", "listing", "listings", "buy", "लिस्टिंग", "खरीद"), "/marketplace",
         "Open Marketplace to browse produce. Use Create listing to offer your crop, quantity and asking price.", "उपज देखने के लिए मार्केटप्लेस खोलें। अपनी फसल, मात्रा और कीमत के साथ लिस्टिंग बनाएँ।"),
        (("sell", "hold", "बेच", "बेचना", "बेचनी", "बेचूं", "भंडारण"), "/recommendation",
         "Open Sell / Hold and enter your crop, mandi, quantity and storage plans to compare recorded price trends with storage costs.", "बेचें / रोकें पृष्ठ पर फसल, मंडी, मात्रा और भंडारण विवरण भरकर भाव के रुझान व भंडारण खर्च की तुलना करें।"),
        (("crop recommendation", "recommend a crop", "फसल सुझाव", "कौन सी फसल उगाऊं"), "/crop-recommendation",
         "Open Crop Recommendation and enter your soil N, P, K, pH, temperature, humidity and rainfall values.", "फसल सुझाव में मिट्टी के N, P, K, pH, तापमान, नमी और वर्षा के मान भरें।"),
        (("profile", "प्रोफ़ाइल", "प्रोफाइल"), "/profile", "Open Profile to view and edit your farmer details.", "किसान विवरण देखने और बदलने के लिए प्रोफ़ाइल खोलें।"),
        (("notification", "notifications", "सूचनाएँ", "सूचना"), "/notifications", "Open Notifications to review your app alerts.", "ऐप की सूचनाएँ देखने के लिए सूचना पृष्ठ खोलें।"),
        (("dashboard", "डैशबोर्ड"), "/dashboard", "The Dashboard summarizes your selected crop, health, market and weather information.", "डैशबोर्ड पर चुनी गई फसल, स्वास्थ्य, बाजार और मौसम का सार देखें।"),
    ]
    for terms, path, en, hi in navigation:
        if mentions(text, *terms):
            return reply(pick(en, hi), path)

    personal = mentions(text, "my crops", "my crop", "my plantings", "मेरी फसल", "मेरी फसलें", "मेरी सक्रिय फसलें")
    personal = personal or (mentions(text, "my", "मेरी") and mentions(text, "crops", "crop", "फसलें", "फसल"))
    market = mentions(text, "price", "prices", "rate", "rates", "mandi", "market", "trend", "trends", "भाव", "कीमत", "मंडी", "रुझान", "बाज़ार", "बाजार")
    health = mentions(text, "disease", "diseases", "pest", "pests", "symptoms", "precautions", "health", "treatment", "रोग", "बीमारी", "बीमारियाँ", "कीट", "लक्षण", "सावधानियाँ", "इलाज")
    fertilizer = mentions(text, "fertilizer", "fertilizers", "fertiliser", "खाद", "उर्वरक", "npk")
    season_words = {"RABI": ("rabi", "winter", "रबी"), "KHARIF": ("kharif", "monsoon", "खरीफ", "ख़रीफ़"), "ZAID": ("zaid", "summer", "जायद")}
    seasons = [key for key, terms in season_words.items() if mentions(text, *terms)]
    planning = bool(seasons) or mentions(text, "season", "seasons", "sow", "sowing", "harvest", "बुवाई", "कटाई", "ऋतु")
    crop_question = mentions(text, "crop", "crops", "grow", "tell me about", "फसल", "फसलें", "के बारे में")
    diseases = [d for d in knowledge.list_diseases() if mentions(text, d["name"])]
    pests = [p for p in knowledge.list_pests() if mentions(text, p["name"])]
    health = health or bool(diseases or pests)
    if not any((personal, market, health, fertilizer, planning, crop_question)):
        return reply(help_text)

    crops = list(db.scalars(select(Crop).where(Crop.supported.is_(True)).order_by(Crop.name)))
    matched = [c for c in crops if mentions(text, c.id, *c.name.split(" / "), *CROP_ALIASES.get(c.id, ()))]
    # Black/Green Gram are distinct crops from Gram (chickpea).
    if mentions(text, "black gram", "green gram"):
        matched = [c for c in matched if c.id != "chickpea"]
    if len(matched) > 1:
        return reply(pick("Please ask about one crop at a time: ", "एक बार में एक फसल पूछें: ") + ", ".join(c.name for c in matched))
    crop = matched[0] if matched else None

    if personal and not (market or health or fertilizer):
        stmt = select(FarmerCrop, Crop).join(Crop).where(FarmerCrop.user_id == user.id)
        if crop:
            stmt = stmt.where(FarmerCrop.crop_id == crop.id)
        if mentions(text, "active", "सक्रिय"):
            stmt = stmt.where(FarmerCrop.status == "ACTIVE")
        rows = db.execute(stmt.order_by(FarmerCrop.created_at.desc()).limit(10)).all()
        lines = [f"{c.name} — {p.status}; " + pick("harvest", "कटाई") + f": {p.expected_harvest_date or '—'}" for p, c in rows]
        return reply("\n".join(lines) or pick("You have no matching crop records. Add your planting in My Crops.", "आपकी कोई मिलती फसल दर्ज नहीं है। मेरी फसलें में फसल जोड़ें।"), "/crops")

    if market:
        if crop is None:
            return reply(pick("Which crop? Include the crop and optionally the mandi, for example ‘wheat price in Azadpur’.", "कौन सी फसल? फसल और मंडी लिखें, जैसे ‘गेहूँ का भाव दिल्ली’।"), "/market")
        markets = list(db.scalars(select(Market)))
        # Match full names, cities and distinctive name words, excluding generic words.
        selected = [m.id for m in markets if mentions(text, m.name, m.city, *[w for w in m.name.split() if w.lower() not in {"mandi", "market", "apmc"}])]
        if mentions(text, "दिल्ली"):
            selected = [m.id for m in markets if m.state == "Delhi"]
        if not selected and mentions(text, "in", "at", "में"):
            return reply(pick("Please use a mandi or city from the Market page, for example ‘wheat price in Azadpur’.", "मंडी पृष्ठ की मंडी या शहर का नाम लिखें, जैसे ‘गेहूँ का भाव दिल्ली’।"), "/market")
        rows = [(p, c, m) for p, c, m in latest_per_combo(db) if c.id == crop.id and (not selected or m.id in selected)]
        wants_trend = mentions(text, "trend", "trends", "रुझान")
        history_map = get_history_bulk(db, days=31) if wants_trend else {}
        lines = [pick("Latest recorded prices • AgriSense reference data", "नवीनतम दर्ज भाव • AgriSense संदर्भ डेटा")]
        for price, c, m in rows[:5]:
            lines.append(f"{c.name} · {m.name}: ₹{price.modal_price:,.0f}/" + pick("quintal", "क्विंटल") + f" ({price.price_date.isoformat()})")
            if wants_trend:
                history = history_map.get((c.id, m.id), [])
                if len(history) > 7:
                    lines.append(pick("7-day change", "7 दिन का बदलाव") + f": {compute_trends(history)['trend7d']:+.2f}%")
                else:
                    lines.append(pick("Insufficient history for a 7-day trend.", "7 दिन के रुझान के लिए पर्याप्त इतिहास नहीं है।"))
        return reply("\n".join(lines) if rows else pick("No recorded prices match this crop and mandi.", "इस फसल और मंडी के भाव दर्ज नहीं हैं।"), "/market")

    if health:
        entries = diseases + pests
        if crop:
            if entries:
                entries = [e for e in entries if crop.id in e["crop_ids"]]
            elif mentions(text, "pest", "pests", "कीट"):
                entries = knowledge.pests_for_crop(crop.id)
            else:
                entries = knowledge.diseases_for_crop(crop.id)
        if not entries:
            return reply(pick("Include a crop or a catalog disease/pest name, for example ‘diseases of wheat’.", "फसल या रोग/कीट का नाम लिखें, जैसे ‘गेहूँ के रोग’।"), "/health")
        lines = [pick("AgriSense crop health catalog", "AgriSense फसल स्वास्थ्य सूची")]
        for entry in entries[:3]:
            info = entry["knowledge"]
            lines.append(entry["name"] + " — " + "; ".join(info.get("symptoms", [])[:2]))
            lines.append(info.get("recommended_action", ""))
        if hindi:
            lines.append("सूची में रोग के नाम और विस्तृत मार्गदर्शन अंग्रेज़ी में उपलब्ध हैं।")
        return reply("\n".join(lines), "/health")

    if fertilizer and crop and not hindi:
        profile = knowledge.CROP_FERTILIZER_PROFILES.get(crop.id)
        if profile:
            return reply(f"{crop.name} — AgriSense fertilizer guidance\n{profile}\nConfirm application rates with your soil test and local agricultural guidance.", "/fertilizer")
    if fertilizer:
        return reply(pick("Open Fertilizer, select your crop, growth stage and soil condition for the app’s guidance. Use soil-test values for the fertilizer prediction form.", "उर्वरक पृष्ठ में फसल, विकास अवस्था और मिट्टी की स्थिति चुनें। उर्वरक सुझाव के लिए मिट्टी की जाँच के मान भरें।"), "/fertilizer")
    if crop:
        return reply(f"{crop.name} · {crop.season}\n" + pick("Sowing", "बुवाई") + f": {crop.sowing_window or '—'}\n" + pick("Harvest", "कटाई") + f": {crop.harvest_window or '—'}", "/crops")
    if len(seasons) == 1:
        return reply(seasons[0] + "\n" + ", ".join(c.name for c in crops if c.season == seasons[0]), "/crops")
    return reply(pick("Include a crop name or a season: Rabi, Kharif or Zaid.", "फसल का नाम या मौसम लिखें: रबी, खरीफ या जायद।"), "/crops")
