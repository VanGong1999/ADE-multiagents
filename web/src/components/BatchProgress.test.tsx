import {renderToStaticMarkup} from "react-dom/server";
import {afterEach, expect, it, vi} from "vitest";
import {I18nProvider} from "../i18n";
import {StopGuidance} from "./BatchProgress";

afterEach(() => { vi.unstubAllGlobals(); });

it.each([["zh-CN", "单独重跑此文件"], ["en", "retry this file on its own"]])(
  "explains memory recovery in %s without reporting a broken upload", (locale, hint) => {
    vi.stubGlobal("sessionStorage", {getItem: () => locale});
    vi.stubGlobal("document", {documentElement: {lang: locale}});
    const message = (status: string) => renderToStaticMarkup(
      <I18nProvider><StopGuidance job={{status, error_code:"ENGINE_MEMORY_LIMIT"}}/></I18nProvider>
    );
    expect(message("failed")).toContain(hint);
    expect(message("running")).toBe("");
  }
);
