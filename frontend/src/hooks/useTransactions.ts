import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  attachImportHash,
  bulkCreateTransactions,
  createTransaction,
  deleteTransaction,
  fetchAllTransactionsInRange,
  fetchImportLinkCandidates,
  fetchTransferMatches,
  fetchTransferSuggestions,
  fetchTransactions,
  fetchTransactionYears,
  mergeTransfer,
  updateTransaction,
  type TransactionFilters,
  type TransferSuggestionScope,
} from "@/api/transactions";
import type { TransactionInput } from "@/types";

function useInvalidateAfterTransactionChange() {
  const queryClient = useQueryClient();
  return () => {
    queryClient.invalidateQueries({ queryKey: ["transactions"] });
    // Without this, a second CSV import of the same date range within
    // staleTime (see main.tsx) would check for duplicates against a cached
    // list from *before* the first import finished — and find none, which
    // is exactly the case the duplicate check exists to catch.
    queryClient.invalidateQueries({ queryKey: ["transactions-duplicate-check"] });
    queryClient.invalidateQueries({ queryKey: ["transaction-years"] });
    queryClient.invalidateQueries({ queryKey: ["transfer-suggestions"] });
    queryClient.invalidateQueries({ queryKey: ["transfer-matches"] });
    queryClient.invalidateQueries({ queryKey: ["dashboard-summary"] });
    queryClient.invalidateQueries({ queryKey: ["net-worth-summary"] });
    queryClient.invalidateQueries({ queryKey: ["category-spending-report"] });
    queryClient.invalidateQueries({ queryKey: ["category-ranking"] });
    queryClient.invalidateQueries({ queryKey: ["budget-status"] });
    queryClient.invalidateQueries({ queryKey: ["financial-alerts"] });
    queryClient.invalidateQueries({ queryKey: ["advice"] });
    queryClient.invalidateQueries({ queryKey: ["cash-flow"] });
  };
}

export function useTransactions(filters: TransactionFilters) {
  return useQuery({
    queryKey: ["transactions", filters],
    queryFn: () => fetchTransactions(filters),
  });
}

/** CSV import's duplicate check (see pages/CsvImportPage.tsx) — every
 * existing transaction for one account within the imported date range, so
 * re-importing an overlapping bank export can be told apart from new rows. */
export function useTransactionsForDuplicateCheck(
  accountId: number | null,
  startDate: string | null,
  endDate: string | null
) {
  return useQuery({
    queryKey: ["transactions-duplicate-check", accountId, startDate, endDate],
    queryFn: () => fetchAllTransactionsInRange({ account_id: accountId!, start_date: startDate!, end_date: endDate! }),
    enabled: accountId !== null && startDate !== null && endDate !== null,
  });
}

export function useTransactionYears() {
  return useQuery({
    queryKey: ["transaction-years"],
    queryFn: fetchTransactionYears,
  });
}

export function useCreateTransaction() {
  const invalidate = useInvalidateAfterTransactionChange();
  return useMutation({
    mutationFn: (input: TransactionInput) => createTransaction(input),
    onSuccess: invalidate,
  });
}

export function useUpdateTransaction() {
  const invalidate = useInvalidateAfterTransactionChange();
  return useMutation({
    mutationFn: ({ id, input }: { id: number; input: Partial<TransactionInput> }) =>
      updateTransaction(id, input),
    onSuccess: invalidate,
  });
}

export function useBulkCreateTransactions() {
  const invalidate = useInvalidateAfterTransactionChange();
  return useMutation({
    mutationFn: ({ items, source }: { items: TransactionInput[]; source: string }) =>
      bulkCreateTransactions(items, source),
    onSuccess: invalidate,
  });
}

export function useDeleteTransaction() {
  const invalidate = useInvalidateAfterTransactionChange();
  return useMutation({
    mutationFn: (id: number) => deleteTransaction(id),
    onSuccess: invalidate,
  });
}

export function useTransferMatches(transactionId: number | null) {
  return useQuery({
    queryKey: ["transfer-matches", transactionId],
    queryFn: () => fetchTransferMatches(transactionId!),
    enabled: transactionId !== null,
  });
}

export function useTransferSuggestions(
  scope: TransferSuggestionScope,
  importLogId?: number | null,
  enabled = true,
) {
  return useQuery({
    queryKey: ["transfer-suggestions", scope, importLogId ?? null],
    queryFn: () => fetchTransferSuggestions(scope, importLogId),
    enabled,
  });
}

export function useMergeTransfer() {
  const invalidate = useInvalidateAfterTransactionChange();
  return useMutation({
    mutationFn: mergeTransfer,
    onSuccess: invalidate,
  });
}

export function useImportLinkCandidates(
  params: { account_id: number; amount: string; date: string; type?: "expense" | "income" } | null,
) {
  return useQuery({
    queryKey: ["import-link-candidates", params],
    queryFn: () => fetchImportLinkCandidates(params!),
    enabled: params !== null,
  });
}

export function useAttachImportHash() {
  const invalidate = useInvalidateAfterTransactionChange();
  return useMutation({
    mutationFn: ({
      transactionId,
      account_id,
      import_hash,
    }: {
      transactionId: number;
      account_id: number;
      import_hash: string;
    }) => attachImportHash(transactionId, { account_id, import_hash }),
    onSuccess: invalidate,
  });
}
