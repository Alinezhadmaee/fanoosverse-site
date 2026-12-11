"""
Module: preflight_gate.py
Description: Validates scraped and sanitized content against data quality, structural, and
CS/AI domain-relevance criteria. Detects and flags expired or closed job listings ('آگهی منقضی شده')
as metadata without rejecting them, ensuring complete historical coverage of Iran's AI/CS job market.
Evaluates minimum character thresholds, Persian script ratios, document structure, and Computer Science /
AI domain relevance to reject corrupted, empty, error-page, or non-tech payloads before downstream AI
agents consume API quota.
"""
import logging
import re
from typing import List, Optional, Tuple

from models import PreflightReport

try:
    from logger import get_logger
    logger = get_logger(__name__)
except ImportError:
    logging.basicConfig(
        level=logging.DEBUG,
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"
    )
    logger = logging.getLogger("preflight_gate")


 
# Custom Exception (Optional Strict Mode Hook)
class PreflightRejectedError(Exception):
    """Raised when a caller requests strict exception raising on pre-flight rejection."""
    def __init__(self, reason: str, report: PreflightReport):
        super().__init__(f"Pre-flight gate rejected job ad: {reason}")
        self.reason = reason
        self.report = report


 
# Core Pre-Flight Content, Quality & Domain Relevance Gate
class PreflightGate:
    """
    Evaluates extracted and sanitized job advertisement primitives prior to downstream
    agent handoff. Preserves expired listings with metadata flags while blocking
    corrupted, empty, soft-404, or out-of-scope (non-CS/AI) pages.
    """

    # Signatures indicating a job listing is closed/expired (Flagged as metadata, NOT rejected)
    EXPIRED_SIGNATURES: List[str] = [
        "آگهی منقضی شده",
        "این آگهی منقضی شده",
        "مهلت ارسال رزومه برای این آگهی تمام شده",
        "مهلت ارسال رزومه تمام شده",
        "مهلت آگهی به پایان رسیده",
        "فرصت شغلی منقضی شده",
        "این موقعیت شغلی بسته شده",
        "آگهی استخدام منقضی",
        "غیرفعال شده است",
        "استخدام در این ردیف شغلی به پایان رسیده",
        "job posting has expired",
        "no longer accepting applications",
        "this job is closed",
    ]

    # Signatures indicating a Soft-404, deleted post, or server crash page
    SOFT_404_SIGNATURES: List[str] = [
        "صفحه مورد نظر یافت نشد",
        "صفحه‌ای که به دنبال آن بودید پیدا نشد",
        "خطای ۴۰۴",
        "خطای 404",
        "آگهی مورد نظر یافت نشد",
        "این صفحه وجود ندارد",
        "404 not found",
        "page not found",
        "502 bad gateway",
        "503 service temporarily unavailable",
        "internal server error",
    ]

    # Signatures indicating a login wall hiding the actual job description on short pages
    LOGIN_WALL_SIGNATURES: List[str] = [
        "برای مشاهده متن کامل آگهی وارد شوید",
        "جهت مشاهده اطلاعات تماس و متن آگهی وارد حساب کاربری",
        "لطفا برای مشاهده جزئیات آگهی وارد شوید",
    ]

    # -----------------------------------------------------------------
    # CS / Software Engineering / AI Domain Relevance Dictionaries
    # -----------------------------------------------------------------

    # Explicit non-tech role titles that should be rejected immediately unless paired with a CS/AI title
    NON_TECH_TITLE_DISQUALIFIERS: Tuple[str, ...] = (
        "کارشناس فروش",
        "فروشنده",
        "مدیر فروش",
        "سرپرست فروش",
        "بازاریاب",
        "ویزیتور",
        "منشی",
        "مسئول دفتر",
        "حسابدار",
        "کمک حسابدار",
        "صندوقدار",
        "انباردار",
        "راننده",
        "پیک موتوری",
        "نگهبان",
        "آبدارچی",
        "نظافتچی",
        "کلینیک زیبایی",
        "سالن زیبایی",
        "پزشک",
        "پرستار",
        "مشاور املاک",
        "کارشناس تماس",
        "پشتیبان تلفنی",
        "امور مشتریان",
        "ادمین اینستاگرام",
        "وکیل",
        "کارشناس حقوقی",
        "طراح لباس",
        "مهندس عمران",
        "مهندس معمار",
    )

    # Strong CS / AI / Software indicators in the job title
    CS_AI_TITLE_KEYWORDS: Tuple[str, ...] = (
        "برنامه نویس",
        "برنامه‌نویس",
        "توسعه دهنده",
        "توسعه‌دهنده",
        "هوش مصنوعی",
        "یادگیری ماشین",
        "یادگیری عمیق",
        "علم داده",
        "دیتا ساینتیست",
        "مهندس داده",
        "تحلیلگر داده",
        "دیتا آنالیست",
        "پردازش زبان طبیعی",
        "بینایی ماشین",
        "مهندس نرم افزار",
        "مهندس نرم‌افزار",
        "معمار نرم افزار",
        "معمار نرم‌افزار",
        "بک اند",
        "بک‌اند",
        "فرانت اند",
        "فرانت‌اند",
        "فول استک",
        "فول‌استک",
        "دواپس",
        "امنیت سایبری",
        "امنیت شبکه",
        "کارشناس شبکه",
        "مهندس شبکه",
        "پایگاه داده",
        "پایتون",
        "جاوا",
        "اندروید",
        "فلاتر",
        "لینوکس",
        "تست نرم افزار",
        "تست نرم‌افزار",
        "اسکرام مستر",
        "مدیر فنی",
    )

    # Persian CS / AI technical terms matched in title + body
    PERSIAN_TECH_KEYWORDS: Tuple[str, ...] = (
        "برنامه نویسی",
        "برنامه‌نویسی",
        "برنامه نویس",
        "برنامه‌نویس",
        "توسعه دهنده",
        "توسعه‌دهنده",
        "مهندسی نرم افزار",
        "مهندسی نرم‌افزار",
        "توسعه نرم افزار",
        "توسعه نرم‌افزار",
        "هوش مصنوعی",
        "یادگیری ماشین",
        "ماشین لرنینگ",
        "یادگیری عمیق",
        "دیپ لرنینگ",
        "علم داده",
        "دیتا ساینس",
        "دیتا ساینتیست",
        "مهندس داده",
        "تحلیلگر داده",
        "کاوش داده",
        "داده‌کاوی",
        "داده کاوی",
        "پردازش زبان طبیعی",
        "بینایی ماشین",
        "بینایی کامپیوتر",
        "مدل زبانی",
        "شبکه عصبی",
        "پایتون",
        "جاوا اسکریپت",
        "تایپ اسکریپت",
        "بک اند",
        "بک‌اند",
        "فرانت اند",
        "فرانت‌اند",
        "فول استک",
        "فول‌استک",
        "دواپس",
        "داکر",
        "کوبرنتیز",
        "لینوکس",
        "گیت",
        "پایگاه داده",
        "بانک اطلاعاتی",
        "وب سرویس",
        "میکروسرویس",
        "الگوریتم",
        "ساختمان داده",
        "امنیت سایبری",
        "تست نفوذ",
    )

    # English CS / AI technical terms matched via strict word boundaries (\b)
    ENGLISH_TECH_REGEX = re.compile(
        r"\b(?:"
        r"python|java|javascript|typescript|golang|rust|c\+\+|c#|scala|kotlin|swift|php|ruby|dart|"
        r"react|reactjs|vue|vuejs|angular|nextjs|next\.js|nodejs|node\.js|django|flask|fastapi|"
        r"spring|laravel|dotnet|\.net|asp\.net|flutter|android|ios|"
        r"sql|postgresql|postgres|mysql|mongodb|redis|elasticsearch|qdrant|milvus|pinecone|neo4j|"
        r"docker|kubernetes|k8s|devops|ci/cd|jenkins|gitlab|github|git|linux|ubuntu|bash|ansible|terraform|"
        r"aws|azure|gcp|microservice|microservices|graphql|rest\s*api|restful|grpc|kafka|rabbitmq|celery|"
        r"machine\s*learning|deep\s*learning|artificial\s*intelligence|data\s*science|data\s*scientist|"
        r"data\s*engineer|data\s*analyst|mlops|llm|llms|rag|nlp|computer\s*vision|neural\s*network|"
        r"pytorch|tensorflow|keras|scikit-learn|sklearn|pandas|numpy|scipy|spark|hadoop|airflow|mlflow|"
        r"huggingface|langchain|langgraph|llamaindex|openai|vllm| ollama|"
        r"software\s*engineer|software\s*developer|backend|front-end|frontend|fullstack|full-stack|"
        r"sre|cybersecurity|penetration\s*testing|devsecops"
        r")\b",
        re.IGNORECASE,
    )

    # Non-tech office software phrases stripped before keyword matching so "نرم‌افزار CRM" doesn't trigger "نرم‌افزار"
    OFFICE_SOFTWARE_NOISE: Tuple[str, ...] = (
        "نرم‌افزار crm",
        "نرم افزار crm",
        "نرم‌افزار هلو",
        "نرم افزار هلو",
        "نرم‌افزار سپیدار",
        "نرم افزار سپیدار",
        "نرم‌افزارهای آفیس",
        "نرم افزارهای آفیس",
        "نرم‌افزارهای اداری",
        "نرم افزارهای اداری",
        "نرم‌افزار حسابداری",
        "نرم افزار حسابداری",
    )

    # Regex matching Persian/Arabic Unicode script characters
    PERSIAN_CHAR_REGEX = re.compile(r"[\u0600-\u06FF\uFB50-\uFDFF\uFE70-\uFEFF]")
    # Regex matching Latin alphabetic characters
    LATIN_CHAR_REGEX = re.compile(r"[A-Za-z]")
    # Common UTF-8 / Windows-1256 Mojibake sequences when Persian text is mis-decoded as Latin-1
    MOJIBAKE_REGEX = re.compile(r"(?:Ø[\x80-\xBF]|Ù[\x80-\xBF]|Ú[\x80-\xBF]|Û[\x80-\xBF]){3,}")

    def __init__(
        self,
        min_description_chars: int = 80,
        min_title_chars: int = 2,
        min_persian_ratio_warn: float = 0.15,
        enforce_cs_ai_domain: bool = True,
    ):
        self.min_description_chars = min_description_chars
        self.min_title_chars = min_title_chars
        self.min_persian_ratio_warn = min_persian_ratio_warn
        self.enforce_cs_ai_domain = enforce_cs_ai_domain
        logger.debug(
            f"Initialized PreflightGate (min_description_chars={self.min_description_chars}, "
            f"min_title_chars={self.min_title_chars}, "
            f"min_persian_ratio_warn={self.min_persian_ratio_warn}, "
            f"enforce_cs_ai_domain={self.enforce_cs_ai_domain})"
        )

    def evaluate(
        self,
        raw_title: Optional[str],
        raw_text: Optional[str],
        raw_company: Optional[str] = None,
        job_id: str = "N/A",
        platform: str = "unknown",
        url: str = "",
    ) -> PreflightReport:
        """
        Runs the complete pre-flight inspection suite on a scraped job ad and returns
        a validated PreflightReport. Never discards expired ads unless the body is empty
        or out of the CS/AI domain scope.
        """
        log_ctx = f"[job_id={job_id} | platform={platform}]"
        title_clean = (raw_title or "").strip()
        text_clean = (raw_text or "").strip()
        warnings: List[str] = []

        char_count = len(text_clean)
        word_count = len(text_clean.split()) if text_clean else 0
        persian_ratio = self._compute_persian_ratio(f"{title_clean} {text_clean}")

        logger.info(
            f"{log_ctx} Starting Pre-Flight Gate inspection "
            f"(title_len={len(title_clean)}, char_count={char_count}, "
            f"word_count={word_count}, persian_ratio={persian_ratio:.2f})."
        )

        # -----------------------------------------------------------------
        # STEP 1: Check for Expired / Closed Job Indicators (Metadata Flag Only)
        # -----------------------------------------------------------------
        is_expired, matched_expired_phrase = self._detect_expiration(title_clean, text_clean)
        if is_expired:
            logger.info(
                f"{log_ctx} [Pre-Flight Step 1] Expired job listing detected via phrase: "
                f"'{matched_expired_phrase}'. Flagging is_expired=True and PRESERVING for market analysis."
            )
            warnings.append(f"EXPIRED_LISTING_PRESERVED: '{matched_expired_phrase}'")
        else:
            logger.debug(f"{log_ctx} [Pre-Flight Step 1] Listing appears active (no expiration phrases matched).")

        # -----------------------------------------------------------------
        # STEP 2: Check for Corrupted Encoding / Mojibake
        # -----------------------------------------------------------------
        if self._has_mojibake(title_clean) or self._has_mojibake(text_clean):
            reason = "CORRUPTED_ENCODING_MOJIBAKE"
            logger.error(
                f"{log_ctx} [Pre-Flight Step 2] REJECTED ({reason}): Detected mis-decoded Latin-1/UTF-8 mojibake."
            )
            return self._build_report(
                passed=False,
                is_expired=is_expired,
                expired_phrase=matched_expired_phrase,
                char_count=char_count,
                word_count=word_count,
                persian_ratio=persian_ratio,
                rejection_reason=reason,
                warnings=warnings,
            )

        # -----------------------------------------------------------------
        # STEP 3: Check for Soft-404 or Server Error Pages
        # -----------------------------------------------------------------
        soft_404_match = self._detect_soft_404(title_clean, text_clean, char_count)
        if soft_404_match:
            reason = f"SOFT_404_OR_ERROR_PAGE ({soft_404_match})"
            logger.warning(
                f"{log_ctx} [Pre-Flight Step 3] REJECTED ({reason}): Page is a dead link or error stub."
            )
            return self._build_report(
                passed=False,
                is_expired=is_expired,
                expired_phrase=matched_expired_phrase,
                char_count=char_count,
                word_count=word_count,
                persian_ratio=persian_ratio,
                rejection_reason=reason,
                warnings=warnings,
            )

        # -----------------------------------------------------------------
        # STEP 4: Validate Job Title Presence
        # -----------------------------------------------------------------
        if len(title_clean) < self.min_title_chars:
            reason = f"MISSING_OR_SHORT_TITLE (len={len(title_clean)} < {self.min_title_chars})"
            logger.warning(f"{log_ctx} [Pre-Flight Step 4] REJECTED ({reason}).")
            return self._build_report(
                passed=False,
                is_expired=is_expired,
                expired_phrase=matched_expired_phrase,
                char_count=char_count,
                word_count=word_count,
                persian_ratio=persian_ratio,
                rejection_reason=reason,
                warnings=warnings,
            )

        # -----------------------------------------------------------------
        # STEP 5: Validate Minimum Description Character Threshold & Login Walls
        # -----------------------------------------------------------------
        effective_char_count = char_count
        if is_expired and matched_expired_phrase:
            effective_char_count = len(text_clean.replace(matched_expired_phrase, "").strip())

        if effective_char_count < self.min_description_chars:
            login_wall = self._detect_login_wall(text_clean)
            if login_wall:
                reason = f"TRUNCATED_BY_LOGIN_WALL ('{login_wall}')"
            elif is_expired:
                reason = (
                    f"EXPIRED_STUB_NO_CONTENT (effective_chars={effective_char_count} < "
                    f"{self.min_description_chars}; platform removed job body)"
                )
            else:
                reason = (
                    f"BELOW_MIN_CHAR_THRESHOLD (chars={char_count} < {self.min_description_chars})"
                )

            logger.warning(f"{log_ctx} [Pre-Flight Step 5] REJECTED ({reason}).")
            return self._build_report(
                passed=False,
                is_expired=is_expired,
                expired_phrase=matched_expired_phrase,
                char_count=char_count,
                word_count=word_count,
                persian_ratio=persian_ratio,
                rejection_reason=reason,
                warnings=warnings,
            )

        # -----------------------------------------------------------------
        # STEP 6: Evaluate Persian vs. English Script Ratio
        # -----------------------------------------------------------------
        if persian_ratio < self.min_persian_ratio_warn:
            latin_count = len(self.LATIN_CHAR_REGEX.findall(text_clean))
            if latin_count >= (self.min_description_chars // 2):
                warn_msg = (
                    f"LOW_PERSIAN_RATIO_ENGLISH_AD (persian_ratio={persian_ratio:.2f}; "
                    f"contains {latin_count} Latin chars)"
                )
                warnings.append(warn_msg)
                logger.info(
                    f"{log_ctx} [Pre-Flight Step 6] {warn_msg} -> Allowing English-language tech job ad."
                )
            else:
                reason = f"NON_LINGUISTIC_GARBAGE (persian_ratio={persian_ratio:.2f}, latin_chars={latin_count})"
                logger.warning(f"{log_ctx} [Pre-Flight Step 6] REJECTED ({reason}).")
                return self._build_report(
                    passed=False,
                    is_expired=is_expired,
                    expired_phrase=matched_expired_phrase,
                    char_count=char_count,
                    word_count=word_count,
                    persian_ratio=persian_ratio,
                    rejection_reason=reason,
                    warnings=warnings,
                )

        # -----------------------------------------------------------------
        # STEP 7: Computer Science / Software / AI Domain Relevance Gate
        # -----------------------------------------------------------------
        if self.enforce_cs_ai_domain:
            is_relevant, domain_rejection_reason = self._check_cs_ai_domain_relevance(title_clean, text_clean)
            if not is_relevant:
                logger.warning(
                    f"{log_ctx} [Pre-Flight Step 7] REJECTED ({domain_rejection_reason}): "
                    f"title='{title_clean}' is outside the CS/AI market scope."
                )
                return self._build_report(
                    passed=False,
                    is_expired=is_expired,
                    expired_phrase=matched_expired_phrase,
                    char_count=char_count,
                    word_count=word_count,
                    persian_ratio=persian_ratio,
                    rejection_reason=domain_rejection_reason,
                    warnings=warnings,
                )

        if not raw_company or not raw_company.strip():
            warnings.append("MISSING_COMPANY_NAME")
            logger.debug(f"{log_ctx} [Pre-Flight] Note: raw_company is empty; downstream agent will infer from text.")

        logger.info(
            f"{log_ctx} Pre-Flight Gate PASSED (is_expired={is_expired}, "
            f"chars={char_count}, words={word_count}, warnings={len(warnings)})."
        )
        return self._build_report(
            passed=True,
            is_expired=is_expired,
            expired_phrase=matched_expired_phrase,
            char_count=char_count,
            word_count=word_count,
            persian_ratio=persian_ratio,
            rejection_reason=None,
            warnings=warnings,
        )

     
    # Internal Detection Helpers     
    def _check_cs_ai_domain_relevance(self, title: str, text: str) -> Tuple[bool, Optional[str]]:
        """
        Determines whether a job ad belongs to the Computer Science, Software Engineering,
        Data Science, IT, or AI market.
        """
        title_norm = title.replace("\u200c", " ").lower()
        text_norm = text.replace("\u200c", " ").lower()

        # Remove office-software phrases (e.g. "نرم افزار CRM") so they don't count as tech signals
        cleaned_body = text_norm
        for noise in self.OFFICE_SOFTWARE_NOISE:
            cleaned_body = cleaned_body.replace(noise.replace("\u200c", " "), " ")

        has_tech_title = any(
            kw.replace("\u200c", " ") in title_norm for kw in self.CS_AI_TITLE_KEYWORDS
        ) or bool(self.ENGLISH_TECH_REGEX.search(title_norm))

        # 1. If the title explicitly matches a non-tech role (e.g. Sales, Beauty Clinic, Accountant)
        #    and has no tech/AI title keywords, reject immediately.
        for bad_role in self.NON_TECH_TITLE_DISQUALIFIERS:
            if bad_role.replace("\u200c", " ") in title_norm and not has_tech_title:
                return False, f"OUT_OF_SCOPE_NON_TECH_TITLE ('{bad_role}')"

        # 2. Count distinct Persian and English CS/AI technical keywords across title + cleaned body
        combined = f"{title_norm}\n{cleaned_body}"
        matched_signals = set()

        for p_kw in self.PERSIAN_TECH_KEYWORDS:
            norm_kw = p_kw.replace("\u200c", " ")
            if norm_kw in combined:
                matched_signals.add(norm_kw)

        for match in self.ENGLISH_TECH_REGEX.finditer(combined):
            matched_signals.add(match.group(0).lower())

        # Pass if the title itself is a CS/AI role (with at least 1 tech signal),
        # or if the ad body contains at least 2 distinct CS/AI technical terms.
        if has_tech_title and len(matched_signals) >= 1:
            return True, None
        if len(matched_signals) >= 2:
            return True, None

        return False, f"OUT_OF_SCOPE_NOT_CS_OR_AI (tech_signals={len(matched_signals)})"

    def _detect_expiration(self, title: str, text: str) -> Tuple[bool, Optional[str]]:
        """Checks if the title or text contains any known expired/closed job phrases."""
        combined_lower = f"{title}\n{text}".lower()
        for phrase in self.EXPIRED_SIGNATURES:
            if phrase.lower() in combined_lower:
                return True, phrase
        return False, None

    def _detect_soft_404(self, title: str, text: str, char_count: int) -> Optional[str]:
        """
        Detects Soft-404 or server error messages.
        Checks title unconditionally, and checks body text when page content is short (< 600 chars).
        """
        title_lower = title.lower()
        for sig in self.SOFT_404_SIGNATURES:
            if sig.lower() in title_lower:
                return sig

        if char_count < 600:
            text_lower = text.lower()
            for sig in self.SOFT_404_SIGNATURES:
                if sig.lower() in text_lower:
                    return sig
        return None

    def _detect_login_wall(self, text: str) -> Optional[str]:
        text_lower = text.lower()
        for sig in self.LOGIN_WALL_SIGNATURES:
            if sig.lower() in text_lower:
                return sig
        return None

    def _has_mojibake(self, text: str) -> bool:
        """Detects garbled UTF-8 bytes decoded as Latin-1/CP1252."""
        if not text:
            return False
        return bool(self.MOJIBAKE_REGEX.search(text))

    def _compute_persian_ratio(self, text: str) -> float:
        """Calculates the ratio of Persian/Arabic script characters to total alphabetic letters."""
        if not text:
            return 0.0
        persian_chars = len(self.PERSIAN_CHAR_REGEX.findall(text))
        latin_chars = len(self.LATIN_CHAR_REGEX.findall(text))
        total_alpha = persian_chars + latin_chars
        if total_alpha == 0:
            return 0.0
        return round(persian_chars / total_alpha, 4)

    @staticmethod
    def _build_report(
        passed: bool,
        is_expired: bool,
        expired_phrase: Optional[str],
        char_count: int,
        word_count: int,
        persian_ratio: float,
        rejection_reason: Optional[str],
        warnings: List[str],
    ) -> PreflightReport:
        return PreflightReport(
            passed=passed,
            is_expired=is_expired,
            expired_matched_phrase=expired_phrase,
            char_count=char_count,
            word_count=word_count,
            persian_char_ratio=persian_ratio,
            rejection_reason=rejection_reason,
            warnings=warnings,
        )


 
# Standalone Verification Suite
if __name__ == "__main__":
    print("\n--- RUNNING PREFLIGHT_GATE.PY VERIFICATION SUITE ---\n")
    gate = PreflightGate(min_description_chars=60)

    # Test 1: Active Persian AI Job Ad -> Should PASS (is_expired=False)
    r1 = gate.evaluate(
        raw_title="استخدام مهندس یادگیری عمیق (Deep Learning Engineer)",
        raw_company="فانوس هوش مصنوعی",
        raw_text="ما در تیم فانوس به دنبال یک متخصص هوش مصنوعی مسلط به پایتون، PyTorch و پردازش زبان طبیعی فارسی هستیم.",
        job_id="TEST-ACTIVE-1",
        platform="jobinja"
    )
    assert r1.passed is True
    print(f"✅ Test 1 (Active AI Ad)  : passed={r1.passed} | is_expired={r1.is_expired}")

    # Test 2: Expired Persian AI Job Ad -> Should PASS & PRESERVE (is_expired=True)
    r2 = gate.evaluate(
        raw_title="استخدام متخصص کلان‌داده و مهندس داده",
        raw_company="شرکت داده‌کاوان",
        raw_text=(
            "مهلت ارسال رزومه برای این آگهی تمام شده است.\n"
            "شرح شغل: طراحی و پیاده‌سازی پایپ‌لاین‌های داده، تسلط به SQL، پایتون، Apache Spark و پایگاه‌داده Qdrant."
        ),
        job_id="TEST-EXPIRED-2",
        platform="jobvision"
    )
    assert r2.passed is True and r2.is_expired is True
    print(f"✅ Test 2 (Expired AI Ad) : passed={r2.passed} | is_expired={r2.is_expired}")

    # Test 3: Soft-404 Dead Page -> Should REJECT (passed=False)
    r3 = gate.evaluate(
        raw_title="صفحه مورد نظر یافت نشد - خطای ۴۰۴",
        raw_company=None,
        raw_text="متاسفانه آگهی مورد نظر یافت نشد یا حذف گردیده است.",
        job_id="TEST-404-3",
        platform="iranestekhdam"
    )
    assert r3.passed is False
    print(f"✅ Test 3 (Soft 404)      : passed={r3.passed} | rejection_reason='{r3.rejection_reason}'")

    # Test 4: English-language Tech Job Ad -> Should PASS with Warning
    r4 = gate.evaluate(
        raw_title="Senior AI & LLM Infrastructure Engineer",
        raw_company="Fanoos Labs",
        raw_text=(
            "We are looking for a Senior AI Engineer with strong experience in Python, FastAPI, "
            "vector databases (Qdrant), and RAG pipelines to join our Tehran team."
        ),
        job_id="TEST-ENG-4",
        platform="quera"
    )
    assert r4.passed is True
    print(f"✅ Test 4 (English AI Ad) : passed={r4.passed} | warnings={r4.warnings}")

    # Test 5: Out-of-Scope Beauty Clinic Sales Ad (even mentioning CRM software) -> Should REJECT
    r5 = gate.evaluate(
        raw_title="کارشناس فروش (کلینیک زیبایی-خانم)",
        raw_company="کلینیک دکتر امجدیان",
        raw_text=(
            "استخدام کارشناس فروش کلینیک زیبایی. تسلط به نرم‌افزار CRM و مدیریت اطلاعات مشتریان. "
            "فن بیان قوی و روابط عمومی بالا جهت معرفی خدمات زیبایی."
        ),
        job_id="TEST-BEAUTY-5",
        platform="jobinja"
    )
    assert r5.passed is False
    print(f"✅ Test 5 (Beauty Clinic) : passed={r5.passed} | rejection_reason='{r5.rejection_reason}'\n")