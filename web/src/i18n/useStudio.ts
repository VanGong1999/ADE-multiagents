import { useI18n } from ".";
import { studioEn, studioZh, type StudioKey } from "./studioMessages";
export function useStudio() {
    const { locale } = useI18n();
    return (key: StudioKey, vars?: Record<string, string | number>) => {
        let text: string = (locale === "en" ? studioEn : studioZh)[key];
        for (const [name, value] of Object.entries(vars ?? {}))
            text = text.replaceAll(`{${name}}`, String(value));
        return text;
    };
}
