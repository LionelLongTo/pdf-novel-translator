"""
Ngôn ngữ nguồn của sách (đích luôn là tiếng Việt): danh sách hỗ trợ, tự nhận diện từ văn bản,
và hướng dẫn dịch riêng cho từng ngôn ngữ để đưa vào prompt.
"""
import re
from collections import Counter

DEFAULT_LANGUAGE = "en"

LANGUAGES = {
    "en": {
        "name": "English",
        "label": "Tiếng Anh",
        "guide": """Adapt pronouns ("he", "she", "they", "you") dynamically depending on characters' relationships and ages (e.g., "anh ấy", "cô ấy", "hắn", "nàng", "ông", "bà", "y").""",
        "profanity": """- "fuck" / "fucking" / "for fuck's sake" -> "mẹ kiếp", "địt mẹ", "đụ má", "chó chết", "khốn nạn", "con mẹ nó" (pick what fits the speaker)
- "shit" -> "chết tiệt", "khốn kiếp", "cứt"
- "damn" / "goddamn" / "hell" -> "chết tiệt", "quỷ tha ma bắt", "mẹ nó"
- "bastard" / "son of a bitch" -> "đồ khốn", "thằng chó", "đồ chó đẻ"
- "bitch" -> "con khốn", "con điếm" (by context)""",
    },
    "fr": {
        "name": "French",
        "label": "Tiếng Pháp",
        "guide": """The tu/vous distinction is meaningful: "tu" = intimate, familiar or contemptuous (e.g. "anh/em", "cậu/tớ", "mày/tao"); "vous" to one person = polite or distant (e.g. "ông/tôi", "bà/tôi", "ngài/tôi"). When characters switch between tu and vous, change the Vietnamese pronouns accordingly.
"Il/elle" also refers to things (grammatical gender): translate those as "nó" or repeat the noun, never as a person. "On" is usually "chúng tôi/chúng ta", "người ta" or a subjectless sentence.
Passé simple and imparfait are ordinary narrative past: do not overuse "đã". Titles: Monsieur -> "ông", Madame -> "bà", Mademoiselle -> "cô" (keep the French title only if it is part of the period flavour).""",
        "profanity": """- "putain" / "bordel" -> "mẹ kiếp", "con mẹ nó", "địt mẹ"
- "merde" -> "chết tiệt", "khốn kiếp", "cứt"
- "connard" / "salaud" / "enculé" / "fils de pute" -> "thằng khốn", "đồ khốn nạn", "đồ chó đẻ"
- "salope" -> "con khốn", "con điếm" (by context)
- "ta gueule" / "va te faire foutre" -> "câm mồm", "cút mẹ mày đi\"""",
    },
    "es": {
        "name": "Spanish",
        "label": "Tiếng Tây Ban Nha",
        "guide": """The tú/usted distinction is meaningful ("vos" = tú in Latin America): "tú/vos" = intimate or familiar (e.g. "anh/em", "cậu/tớ", "mày/tao"); "usted" = polite or distant (e.g. "ông/tôi", "bà/tôi"). In Latin American texts "ustedes" is simply plural, not formal. When characters switch forms, change the Vietnamese pronouns accordingly.
Spanish drops subjects: recover who is speaking or acting from the verb ending and context, and state it in Vietnamese when needed. "Su/sus" is ambiguous (his/her/their/your): resolve it from context.
Dialogue uses long dashes (—) with the narrator's words between dashes: keep speech and narration clearly separated. Diminutives (-ito/-ita) carry affection or irony, not only size. Don/Doña + first name -> "ông/bà" + name.""",
        "profanity": """- "joder" / "coño" / "chingar" / "carajo" -> "mẹ kiếp", "địt mẹ", "con mẹ nó"
- "mierda" -> "chết tiệt", "khốn kiếp", "cứt"
- "cabrón" / "hijo de puta" / "pendejo" / "gilipollas" -> "thằng khốn", "đồ chó đẻ", "thằng ngu"
- "puta" / "zorra" -> "con điếm", "con khốn" (by context)
- "vete a la mierda" -> "cút mẹ mày đi\"""",
    },
    "de": {
        "name": "German",
        "label": "Tiếng Đức",
        "guide": """The du/Sie distinction is meaningful: "du/ihr" = intimate, familiar or contemptuous (e.g. "anh/em", "cậu/tớ", "mày/tao"); capitalised "Sie" = polite or distant (e.g. "ông/tôi", "bà/tôi"). Do not confuse "Sie" (you, formal) with "sie" (she/they). When characters switch to du, change the Vietnamese pronouns accordingly.
"Er/sie/es" also refers to things (grammatical gender): translate those as "nó" or repeat the noun. "Man" is "người ta" or a subjectless sentence.
Break long nested sentences with the verb at the end into natural Vietnamese clauses without losing any information. Unpack compound nouns into meaningful Vietnamese phrases. All German nouns are capitalised: capitalise only proper names in Vietnamese. Herr -> "ông", Frau -> "bà/cô".""",
        "profanity": """- "Scheiße" / "verdammte Scheiße" -> "mẹ kiếp", "chết tiệt", "khốn kiếp", "cứt"
- "verdammt" / "verflucht" -> "chết tiệt", "quỷ tha ma bắt"
- "Arschloch" / "Mistkerl" / "Hurensohn" -> "thằng khốn", "đồ khốn nạn", "đồ chó đẻ"
- "Schlampe" -> "con khốn", "con điếm" (by context)
- "verpiss dich" / "halt die Fresse" / "fick dich" -> "cút mẹ mày đi", "câm mồm", "địt mẹ mày\"""",
    },
    "it": {
        "name": "Italian",
        "label": "Tiếng Ý",
        "guide": """The tu/Lei distinction is meaningful: "tu" = intimate, familiar or contemptuous (e.g. "anh/em", "cậu/tớ", "mày/tao"); "Lei" (or "voi" in older or southern texts) = polite or distant (e.g. "ông/tôi", "bà/tôi"). Do not confuse formal "Lei" (you) with "lei" (she). When characters switch forms, change the Vietnamese pronouns accordingly.
Italian drops subjects: recover who is speaking or acting from the verb ending and context, and state it in Vietnamese when needed. "Suo/sua" agrees with the thing owned, not the owner: resolve his/her/your from context.
Passato remoto is ordinary narrative past: do not overuse "đã". Diminutives and augmentatives (-ino, -etto, -one, -accio) carry tone, not only size. Signore -> "ông", Signora -> "bà", Signorina -> "cô".""",
        "profanity": """- "cazzo" / "che cazzo" / "porca puttana" -> "mẹ kiếp", "địt mẹ", "con mẹ nó"
- "merda" -> "chết tiệt", "khốn kiếp", "cứt"
- "stronzo" / "bastardo" / "figlio di puttana" -> "thằng khốn", "đồ khốn nạn", "đồ chó đẻ"
- "puttana" / "troia" -> "con điếm", "con khốn" (by context)
- "vaffanculo" -> "cút mẹ mày đi", "địt mẹ mày\"""",
    },
    "ru": {
        "name": "Russian",
        "label": "Tiếng Nga",
        "guide": """The ты/вы distinction is meaningful: "ты" = intimate, familiar or contemptuous (e.g. "anh/em", "cậu/tớ", "mày/tao"); "вы/Вы" to one person = polite or distant (e.g. "ông/tôi", "bà/tôi"). When characters switch between ты and вы, change the Vietnamese pronouns accordingly.
Write every name in Latin letters with the usual transliteration (Раскольников -> Raskolnikov, Наташа -> Natasha), never in Cyrillic, unless the glossary says otherwise. The same person may appear by first name + patronymic (Родион Романович), surname or diminutives (Родя, Родька): keep the form used, since it shows closeness or respect, but make sure the reader can tell it is one person.
"Он/она/оно" also refers to things (grammatical gender): translate those as "nó" or repeat the noun. Russian has no articles and omits "to be" in the present: supply what natural Vietnamese needs. Verb aspect shows whether an action is completed, repeated or ongoing: convey it with words like "đã", "xong", "cứ", "đang" only where needed.
Dialogue uses long dashes (—) with the narrator's words between dashes: keep speech and narration clearly separated.""",
        "profanity": """- "блядь" / "ёб твою мать" / "пиздец" -> "địt mẹ", "đụ má", "con mẹ nó"
- "хуй" / "нахуй" / "иди на хуй" -> "cặc", "cút mẹ mày đi", "địt mẹ mày"
- "сука" / "мудак" / "сволочь" / "ублюдок" -> "đồ chó đẻ", "thằng khốn", "đồ khốn nạn"
- "дерьмо" / "говно" -> "cứt", "khốn kiếp"
- "чёрт" / "чёрт возьми" / "проклятие" (mild) -> "chết tiệt", "quỷ tha ma bắt\"""",
    },
    "nl": {
        "name": "Dutch",
        "label": "Tiếng Hà Lan",
        "guide": """The je/jij versus u distinction is meaningful: "je/jij/jullie" = intimate, familiar or contemptuous (e.g. "anh/em", "cậu/tớ", "mày/tao"); "u" = polite or distant (e.g. "ông/tôi", "bà/tôi"). In Flemish texts "ge/gij" is an ordinary familiar form, not archaic. When characters switch forms, change the Vietnamese pronouns accordingly.
Do not confuse "ze/zij" (she) with "ze/zij" (they): the verb form tells them apart. "Hij" also refers to things: translate those as "nó" or repeat the noun. "Men" or general "je" is "người ta" or a subjectless sentence.
Break long sentences with the verbs at the end into natural Vietnamese clauses without losing any information, and unpack compound nouns. Diminutives (-je, -tje) are very common and often carry affection or irony, not size. Meneer -> "ông", Mevrouw -> "bà". Beware of false friends with English and German.""",
        "profanity": """- "godverdomme" / "verdomme" -> "mẹ kiếp", "con mẹ nó", "chết tiệt"
- "kut" / "klote" -> "mẹ kiếp", "địt mẹ", "khốn kiếp"
- "klootzak" / "lul" / "eikel" -> "thằng khốn", "đồ khốn nạn", "thằng ngu"
- "hoer" / "teef" / "trut" -> "con điếm", "con khốn" (by context)
- disease curses ("kanker-", "tering-", "tyfus-", "krijg de tering") are very crude insults, not medical terms -> "địt mẹ", "đồ chó chết"
- "rot op" / "hou je bek" -> "cút đi", "câm mồm\"""",
    },
    "ja": {
        "name": "Japanese",
        "label": "Tiếng Nhật",
        "guide": """Speech level carries the relationship: plain form (だ/る), polite (です/ます) and honorific/humble keigo must be reflected through Vietnamese pronouns and particles ("ạ", "thưa"). First-person words (俺, 僕, 私, わし, あたし) and second-person words (お前, 貴様, 君, あなた, てめえ) show gender, age and attitude: choose pronouns accordingly (e.g. 俺/お前 -> "tao/mày" or "tôi/cậu" by context).
Japanese drops subjects and objects constantly: recover who is speaking or acting from context and state it in Vietnamese when needed.
Write names in Hepburn romaji without macrons, never in kanji or kana, keeping the family-name-first order (山田太郎 -> Yamada Taro), unless the glossary says otherwise. If the reading of a name is not given, use the most common reading and keep it consistent; use furigana when present. Suffixes: keep -san, -kun, -chan, -sama, -sensei, -senpai only when natural; otherwise express them through the pronouns.
「」 is dialogue and 『』 is a quotation or title: use normal Vietnamese quotation marks. Onomatopoeia (ドキドキ, ギシギシ) -> vivid Vietnamese từ láy or sound words, never romanized. Text may be broken mid-sentence by line ends, and furigana may appear as stray kana or in parentheses right after the kanji: rejoin sentences and do not translate the furigana twice.""",
        "profanity": """Japanese insults rely on tone and rude pronouns more than on swear words, so match the hostility of the line:
- "くそ" / "くそったれ" / "畜生" -> "mẹ kiếp", "chết tiệt", "khốn kiếp"
- "この野郎" / "てめえ" / "貴様" -> "thằng khốn", "mày", "đồ chó"
- "死ね" / "くたばれ" -> "chết mẹ mày đi", "chết đi"
- "ふざけるな" -> "đừng có giỡn mặt", "mẹ kiếp, đùa tao à"
- "馬鹿" / "アホ" (often mild) -> "đồ ngốc", "thằng ngu" (by context)
- "ビッチ" / "売女" / "あばずれ" -> "con điếm", "con khốn\"""",
    },
    "zh": {
        "name": "Chinese",
        "label": "Tiếng Trung",
        "guide": """The source may be in simplified or traditional characters. Write Chinese personal names, places, sects, titles and techniques in Hán Việt (张伟 -> Trương Vĩ, 北京 -> Bắc Kinh), never in pinyin or Chinese characters, unless the glossary says otherwise. Foreign names transcribed into Chinese go back to their original Latin spelling (约翰 -> John).
Do NOT produce "convert"-style Vietnamese: use Hán Việt only for names and genuine terms, translate everything else into natural modern Vietnamese word order (modifiers after the noun, no "của hắn" chains, no literal 的/了/着).
您 is polite (e.g. "ông/tôi", "ngài/tôi"), 你 is neutral or familiar. Choose pronouns from the setting and relationship: modern stories "anh/em", "cậu/tớ", "tao/mày"; ancient or wuxia/xianxia settings "ta/ngươi", "huynh/muội", "tại hạ", "bổn tọa". Kinship words (哥, 姐, 叔, 阿姨) are often used for non-relatives.
Chinese often drops subjects and has no tense: recover them from context. 他/她/它 sound the same but differ in writing: keep the right person. Translate idioms (成语) by meaning or with an equivalent Vietnamese idiom. Text may be broken mid-sentence by line ends: rejoin sentences.""",
        "profanity": """- "他妈的" / "妈的" / "操" / "我操" / "卧槽" / "靠" -> "mẹ kiếp", "con mẹ nó", "địt mẹ", "đệt"
- "操你妈" / "肏" -> "địt mẹ mày", "đụ má mày"
- "王八蛋" / "混蛋" / "狗日的" / "畜生" -> "thằng khốn", "đồ khốn nạn", "đồ chó đẻ", "đồ súc sinh"
- "傻逼" -> "thằng ngu", "đồ óc chó"
- "婊子" / "贱人" -> "con điếm", "con khốn", "tiện nhân" (historical settings)
- "滚" / "去死" -> "cút", "chết đi\"""",
    },
}

# Chữ viết không có dấu cách: Hiragana + Katakana (chỉ tiếng Nhật có) và chữ Hán (cả Nhật lẫn Trung)
_KANA = re.compile(r"[\u3041-\u309f\u30a1-\u30fa\u30fc-\u30ff]")
_HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")

LANGUAGE_PATTERN = "^(" + "|".join(LANGUAGES) + ")$"

# Các từ chức năng hay gặp nhất: đủ để phân biệt các ngôn ngữ trên văn bản dài
_STOPWORDS = {
    "en": "the and was of to that with his her had you for not were this from they have she would what but it at be".split(),
    "fr": "le la les des une un est dans qui pas vous était avec pour sur mais elle ne du au et il que je ce se son sa plus comme nous".split(),
    "es": "el la los las una un que por con para pero como había más su del y no estaba lo se en de le me al sus muy cuando".split(),
    "de": "der die das und nicht ist ich er sie ein eine mit den war auf zu dem sich von es im hatte aber wie als noch nur wir".split(),
    "it": "il la gli che non una un per con della di era sono più ma come nel alla è e lo si del mi le aveva suo anche ho".split(),
    "ru": "и в не на что он с как это я но его к она по из было был за то же так от все у ты её мы был только бы".split(),
    "nl": "de het een en van ik dat niet hij was ze op te is zijn met voor er aan had maar je om haar naar ook als bij nog uit".split(),
}
_STOPWORDS = {code: set(words) for code, words in _STOPWORDS.items()}


def normalize(code) -> str:
    return code if code in LANGUAGES else DEFAULT_LANGUAGE


def count_cjk(text: str) -> int:
    """Số chữ Hán và Kana trong văn bản."""
    return len(_KANA.findall(text)) + len(_HAN.findall(text))


def count_words(text: str) -> int:
    """Đếm từ; tiếng Nhật/Trung không có dấu cách nên mỗi chữ Hán/Kana được tính là một từ."""
    cjk = count_cjk(text)
    return cjk + len(re.findall(r"\b\w+\b", _HAN.sub(" ", _KANA.sub(" ", text)) if cjk else text))


def detect_language(text: str) -> str:
    """
    Đoán ngôn ngữ nguồn: tiếng Nhật/Trung theo chữ viết, các tiếng khác theo tỉ lệ từ chức năng. Văn bản quá ngắn (PDF scan không có chữ)
    hoặc không giống ngôn ngữ nào thì trả về tiếng Anh, người dùng vẫn chọn lại được.
    """
    text = re.sub(r"--- PAGE \d+ ---", " ", text or "")
    kana, han = len(_KANA.findall(text)), len(_HAN.findall(text))
    letters = sum(ch.isalpha() for ch in text)
    if kana + han >= 50 and kana + han > 0.3 * letters:
        # Văn xuôi tiếng Nhật luôn có nhiều Kana; tiếng Trung gần như không có
        return "ja" if kana > 0.1 * (kana + han) else "zh"
    words = re.findall(r"[^\W\d_]+", text.lower())
    if len(words) < 50:
        return DEFAULT_LANGUAGE
    counts = Counter(words)
    scores = {code: sum(counts[w] for w in stop) / len(words) for code, stop in _STOPWORDS.items()}
    best = max(scores, key=scores.get)
    return best if scores[best] >= 0.12 else DEFAULT_LANGUAGE
