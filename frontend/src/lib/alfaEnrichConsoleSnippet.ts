/**
 * DevTools console snippet for Alfa-Online «История операций».
 * Pure JS source is in alfaEnrichConsoleSnippet.js (pasteable as-is).
 * Clicks each already-rendered operation-cell, stamps data-operation-time,
 * then copies enriched HTML. Does not click «Показать ещё».
 */
import raw from "./alfaEnrichConsoleSnippet.js?raw";

export const ALFA_ENRICH_CONSOLE_SNIPPET = raw.trim();
