import { api } from "@/api/client";
import type { CashbackCategory } from "@/types";

export interface CashbackReport {
  account_id: number | null;
  year: number;
  month: number;
  expected_total: string;
  actual_total: string;
  refund_adjustment_total: string;
  lines: {
    cashback_category_id: number | null;
    cashback_category_name: string | null;
    expected_amount: string;
    actual_amount: string;
    refund_adjustment: string;
  }[];
}

export function fetchCashbackCategories(opts?: {
  accountId?: number;
  year?: number;
  month?: number;
}) {
  const params = new URLSearchParams();
  if (opts?.accountId != null) params.set("account_id", String(opts.accountId));
  if (opts?.year != null) params.set("year", String(opts.year));
  if (opts?.month != null) params.set("month", String(opts.month));
  const qs = params.toString();
  return api.get<CashbackCategory[]>(`/cashback-categories${qs ? `?${qs}` : ""}`);
}

export function createCashbackCategory(input: {
  account_id: number;
  name: string;
  year: number;
  month: number;
  percent: string;
  color?: string | null;
}) {
  return api.post<CashbackCategory>("/cashback-categories", input);
}

export function updateCashbackCategory(
  id: number,
  input: { name?: string; percent?: string; color?: string | null }
) {
  return api.patch<CashbackCategory>(`/cashback-categories/${id}`, input);
}

export function deleteCashbackCategory(id: number) {
  return api.delete<void>(`/cashback-categories/${id}`);
}

export function copyCashbackCategories(payload: {
  account_id: number;
  from_year: number;
  from_month: number;
  to_year: number;
  to_month: number;
}) {
  return api.post<CashbackCategory[]>("/cashback-categories/copy", payload);
}

export function fetchCashbackReport(year: number, month: number, accountId?: number) {
  const params = new URLSearchParams({ year: String(year), month: String(month) });
  if (accountId) params.set("account_id", String(accountId));
  return api.get<CashbackReport>(`/reports/cashback?${params.toString()}`);
}
