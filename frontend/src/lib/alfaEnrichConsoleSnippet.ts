/**
 * Bookmarklet / console snippet for Alfa-Online «История операций».
 * Source is a single `javascript:…` line in alfaEnrichConsoleSnippet.js
 * (works as Chrome bookmark URL and when pasted into DevTools — `javascript:`
 * is a valid JS label). Stamps data-operation-time, then copy(html).
 */
import raw from "./alfaEnrichConsoleSnippet.js?raw";

export const ALFA_ENRICH_CONSOLE_SNIPPET = raw.trim();
