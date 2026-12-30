import {useI18n} from "../i18n";

export function useEngineNames():Record<string,string>{
  const {t}=useI18n();
  return {PDF_TEXT:t("ocr.layer"),FIXTURE:t("ocr.fixture"),
    E01:"MinerU",E02:"GLM-OCR",E03:"PaddleOCR-VL",E04:"PP-OCRv5 Mobile",E09:"Tesseract",E10:"PP-OCRv5 Mobile · CPU"};
}
