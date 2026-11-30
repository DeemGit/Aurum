import { useEffect, useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Copy, Plus, Wand2, X } from "lucide-react";
import { Dialog } from "@/components/ui/Dialog";
import { Button } from "@/components/ui/Button";
import { Input, Label, Select } from "@/components/ui/Input";
import { RefundOfPicker, type RefundAllocationRow } from "@/components/transactions/RefundOfPicker";
import { TagInput } from "@/components/transactions/TagInput";
import { useAccounts } from "@/hooks/useAccounts";
import { useCategories } from "@/hooks/useCategories";
import {
  useAttachImportHash,
  useCreateTransaction,
  useMergeTransfer,
  useTransferMatches,
  useUpdateTransaction,
} from "@/hooks/useTransactions";
import { fetchAccountCashbackRates, fetchCashbackCategories } from "@/api/cashback";
import { ApiError } from "@/api/client";
import { BANK_PRESETS } from "@/lib/bankPresets";
import { computeCashbackAmount } from "@/lib/cashback";
import { useTranslation, type TranslationKey } from "@/lib/i18n";
import { buildHierarchicalCategories, categoryPath, translateCategoryName } from "@/lib/categoryLabels";
import { computeImportHash, toOccurredAtIso } from "@/lib/csv";
import { formatCurrency, formatDeltaSeconds, formatOccurredAt, formatTransactionDate } from "@/lib/format";
import {
  proportionalSplitAmounts,
  suggestFromHistory,
  type HistorySuggestions,
} from "@/lib/suggestFromHistory";
import type { ImportHash, Tag, Transaction, TransactionInput, TransactionSplitInput, TransactionType } from "@/types";

type MergeCandidate = { transaction: Transaction; delta_seconds: number };

interface TransactionFormModalProps {
  open: boolean;
  onClose: () => void;
  transaction?: Transaction | null;
  /** When creating, prefer this account (e.g. the transactions-page filter). */
  defaultAccountId?: number | null;
  /** Open another transaction by id (e.g. refund → original purchase link). */
  onOpenTransaction?: (id: number) => void;
}

const LAST_DEFAULTS_KEY = "aurum:last-transaction-defaults";

interface LastTransactionDefaults {
  account_id: number;
  type: TransactionType;
}

function readLastDefaults(): LastTransactionDefaults | null {
  try {
    const raw = localStorage.getItem(LAST_DEFAULTS_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<LastTransactionDefaults>;
    if (typeof parsed.account_id !== "number" || typeof parsed.type !== "string") return null;
    const allowed: TransactionType[] = ["expense", "income", "transfer", "refund"];
    if (!allowed.includes(parsed.type as TransactionType)) return null;
    return { account_id: parsed.account_id, type: parsed.type as TransactionType };
  } catch {
    return null;
  }
}

function writeLastDefaults(accountId: number, type: TransactionType): void {
  localStorage.setItem(LAST_DEFAULTS_KEY, JSON.stringify({ account_id: accountId, type }));
}

function todayIso() {
  return new Date().toISOString().slice(0, 10);
}

const EMPTY_FORM = {
  type: "expense" as TransactionType,
  account_id: "",
  category_id: "",
  transfer_account_id: "",
  refund_of_transaction_id: "",
  amount: "",
  transfer_amount: "",
  exchange_rate: "",
  fee_amount: "0",
  cashback_category_id: "",
  cashback_amount: "",
  description: "",
  merchant: "",
  notes: "",
  date: todayIso(),
  time: "00:00",
};

interface SplitRowState {
  key: string;
  category_id: string;
  amount: string;
  note: string;
}

// crypto.randomUUID() only exists in secure contexts (HTTPS/localhost) — on plain
// HTTP (e.g. accessing the app by LAN IP) it's undefined and throws a TypeError.
// This key is only a local React list key, never sent to the backend, so a
// Math.random()-based fallback is fine when the Web Crypto API isn't available.
function generateRowKey(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `split-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}

function emptySplitRow(baseCategoryId = ""): SplitRowState {
  // When splitting, baseCategoryId is the parent — the "— no specific
  // subcategory —" option in each row's select (value === form.category_id).
  return { key: generateRowKey(), category_id: baseCategoryId, amount: "", note: "" };
}

// Cents, not floats — a plain Number sum of "0.10" + "0.20" style amounts can
// drift from the transaction total by fractions of a cent, which would
// falsely trip the "must add up exactly" check the backend also enforces.
function toCents(value: string): number {
  const parsed = Number(value);
  return Number.isFinite(parsed) ? Math.round(parsed * 100) : 0;
}

export function TransactionFormModal({
  open,
  onClose,
  transaction,
  defaultAccountId = null,
  onOpenTransaction,
}: TransactionFormModalProps) {
  const { t, language } = useTranslation();
  const { data: accounts } = useAccounts();
  const { data: categories } = useCategories();
  const createTransaction = useCreateTransaction();
  const updateTransaction = useUpdateTransaction();
  const mergeTransferMutation = useMergeTransfer();
  const attachImportHashMutation = useAttachImportHash();
  const [createAsCopy, setCreateAsCopy] = useState(false);
  const transferMatches = useTransferMatches(
    open &&
      !createAsCopy &&
      transaction &&
      (transaction.type === "expense" || transaction.type === "income")
      ? transaction.id
      : null
  );

  const [form, setForm] = useState(EMPTY_FORM);
  const [tags, setTags] = useState<Tag[]>([]);
  const [splitMode, setSplitMode] = useState(false);
  const [splitRows, setSplitRows] = useState<SplitRowState[]>([emptySplitRow(), emptySplitRow()]);
  const [refundAllocations, setRefundAllocations] = useState<RefundAllocationRow[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [previewCandidate, setPreviewCandidate] = useState<MergeCandidate | null>(null);
  const [cashbackAmountTouched, setCashbackAmountTouched] = useState(false);
  // Blocks cashback auto-compute until load effect has written this session's form
  // (otherwise a leftover draft from the previous edit can race and bleed amount).
  const [hydratedKey, setHydratedKey] = useState<number | "new" | null>(null);
  const [importHashes, setImportHashes] = useState<ImportHash[]>([]);
  const [showHashForm, setShowHashForm] = useState(false);
  const [hashAccountId, setHashAccountId] = useState("");
  const [hashDate, setHashDate] = useState(todayIso());
  const [hashTime, setHashTime] = useState("00:00");
  const [hashAmount, setHashAmount] = useState("");
  const [hashDescription, setHashDescription] = useState("");
  const [hashMerchant, setHashMerchant] = useState("");
  const [hashPresetId, setHashPresetId] = useState("");
  const [hashError, setHashError] = useState<string | null>(null);
  const [hashSuccess, setHashSuccess] = useState<string | null>(null);
  const [suggestOpen, setSuggestOpen] = useState(false);
  const [suggestLoading, setSuggestLoading] = useState(false);
  const [suggestions, setSuggestions] = useState<HistorySuggestions | null>(null);

  const cashbackExpectedKey = transaction && !createAsCopy ? transaction.id : "new";
  const cashbackHydrated = hydratedKey === cashbackExpectedKey;
  const cashbackCategoriesQuery = useQuery({
    queryKey: ["cashback-categories", form.account_id],
    queryFn: () => fetchCashbackCategories(Number(form.account_id)),
    enabled:
      open &&
      cashbackHydrated &&
      Boolean(form.account_id) &&
      (form.type === "expense" || form.type === "refund"),
  });
  const cashbackYear = form.date ? Number(form.date.slice(0, 4)) : new Date().getFullYear();
  const cashbackMonth = form.date ? Number(form.date.slice(5, 7)) : new Date().getMonth() + 1;
  const cashbackRatesQuery = useQuery({
    queryKey: ["cashback-rates", form.account_id, cashbackYear, cashbackMonth],
    queryFn: () => fetchAccountCashbackRates(Number(form.account_id), cashbackYear, cashbackMonth),
    enabled:
      open &&
      cashbackHydrated &&
      Boolean(form.account_id) &&
      (form.type === "expense" || form.type === "refund"),
  });
  // Categories with a positive rate for the transaction's month; keep a legacy
  // selection visible even if that month has no rate for it.
  const cashbackCategoryOptions = useMemo(() => {
    const byId = new Map((cashbackCategoriesQuery.data ?? []).map((category) => [category.id, category]));
    const fromRates = (cashbackRatesQuery.data ?? [])
      .filter((row) => Number(row.percent) > 0)
      .map((row) => row.cashback_category ?? byId.get(row.cashback_category_id) ?? null)
      .filter((category): category is NonNullable<typeof category> => category != null);
    const seen = new Set(fromRates.map((category) => category.id));
    const selectedId = form.cashback_category_id ? Number(form.cashback_category_id) : null;
    if (selectedId != null && !seen.has(selectedId)) {
      const selected = byId.get(selectedId);
      if (selected) fromRates.push(selected);
    }
    return fromRates;
  }, [cashbackCategoriesQuery.data, cashbackRatesQuery.data, form.cashback_category_id]);

  const selectedAccount = useMemo(
    () => accounts?.find((account) => String(account.id) === form.account_id) ?? null,
    [accounts, form.account_id]
  );

  useEffect(() => {
    if (!open) {
      // Drop the whole draft so the next open cannot inherit cashback/fields.
      setForm(EMPTY_FORM);
      setTags([]);
      setSplitMode(false);
      setSplitRows([emptySplitRow(), emptySplitRow()]);
      setPreviewCandidate(null);
      setCashbackAmountTouched(false);
      setHydratedKey(null);
      setShowHashForm(false);
      setImportHashes([]);
      setHashError(null);
      setHashSuccess(null);
      setCreateAsCopy(false);
      setError(null);
      setSuggestOpen(false);
      setSuggestLoading(false);
      setSuggestions(null);
      return;
    }
    // Copy-as-new already wrote the form from current inputs — don't wipe it.
    if (createAsCopy) {
      setHydratedKey("new");
      setError(null);
      return;
    }
    if (transaction) {
      setImportHashes(transaction.import_hashes ?? []);
      setHashAccountId(String(transaction.account_id));
      setHashDate(transaction.date);
      setHashAmount(transaction.amount);
      setHashDescription(transaction.description);
      setHashMerchant(transaction.merchant ?? "");
      const hasSplits = transaction.splits.length > 0;
      // A split's categories always share one parent (see
      // routes/transactions.py's _build_splits) — derive that shared base
      // from whichever split's category is still live. If every split's
      // category was since deleted, there's nothing to derive from; the
      // base field is left blank and the user has to pick one again.
      const baseCategory = hasSplits ? transaction.splits.find((split) => split.category)?.category : null;
      const occurred = transaction.occurred_at ? new Date(transaction.occurred_at) : null;
      const time = occurred
        ? `${String(occurred.getHours()).padStart(2, "0")}:${String(occurred.getMinutes()).padStart(2, "0")}`
        : "00:00";
      setForm({
        type: transaction.type,
        account_id: String(transaction.account_id),
        category_id: hasSplits
          ? baseCategory
            ? String(baseCategory.parent_id ?? baseCategory.id)
            : ""
          : transaction.category_id
            ? String(transaction.category_id)
            : "",
        transfer_account_id: transaction.transfer_account_id ? String(transaction.transfer_account_id) : "",
        refund_of_transaction_id: "",
        amount: transaction.amount,
        transfer_amount: transaction.transfer_amount ?? "",
        exchange_rate: transaction.exchange_rate ?? "",
        fee_amount: transaction.fee_amount ?? "0",
        cashback_category_id: transaction.cashback_category_id ? String(transaction.cashback_category_id) : "",
        cashback_amount: transaction.cashback_amount ?? "",
        description: transaction.description,
        merchant: transaction.merchant ?? "",
        notes: transaction.notes ?? "",
        date: transaction.date,
        time,
      });
      setTags(transaction.tags);
      setSplitMode(hasSplits);
      setSplitRows(
        hasSplits
          ? transaction.splits.map((split) => ({
              key: String(split.id),
              category_id: split.category_id ? String(split.category_id) : "",
              amount: split.amount,
              note: split.note ?? "",
            }))
          : [emptySplitRow(), emptySplitRow()]
      );
      const existingAllocs = transaction.refund_allocations ?? [];
      setRefundAllocations(
        existingAllocs.length > 0
          ? existingAllocs.map((alloc) => ({
              expense_transaction_id: alloc.expense_transaction_id,
              amount: alloc.amount,
              summary: alloc.expense ?? {
                id: alloc.expense_transaction_id,
                description: `#${alloc.expense_transaction_id}`,
                merchant: null,
                date: "",
                amount: "0",
              },
            }))
          : transaction.refund_of
            ? [
                {
                  expense_transaction_id: transaction.refund_of.id,
                  amount: transaction.amount,
                  summary: transaction.refund_of,
                },
              ]
            : []
      );
      // Keep stored cashback until the user changes the cashback category.
      setCashbackAmountTouched(true);
      setHydratedKey(transaction.id);
    } else {
      // Create: filter account → last saved create → first account in list.
      const last = readLastDefaults();
      const accountIds = new Set((accounts ?? []).map((account) => account.id));
      let accountId = "";
      if (defaultAccountId != null && accountIds.has(defaultAccountId)) {
        accountId = String(defaultAccountId);
      } else if (last && accountIds.has(last.account_id)) {
        accountId = String(last.account_id);
      } else if (accounts?.[0]) {
        accountId = String(accounts[0].id);
      }
      const type = last?.type ?? EMPTY_FORM.type;
      setForm({ ...EMPTY_FORM, account_id: accountId, type });
      setTags([]);
      setSplitMode(false);
      setSplitRows([emptySplitRow(), emptySplitRow()]);
      setRefundAllocations([]);
      setCashbackAmountTouched(false);
      setHydratedKey("new");
    }
    setError(null);
  }, [open, transaction, accounts, defaultAccountId, createAsCopy]);

  function handleCopyAsNew() {
    if (!transaction || form.type === "transfer") return;
    setForm((prev) => ({
      ...prev,
      amount: "",
      cashback_amount: "",
      transfer_amount: "",
      exchange_rate: "",
      fee_amount: "0",
    }));
    setSplitRows((prev) =>
      prev.map((row) => ({
        ...row,
        key: generateRowKey(),
        amount: "",
      })),
    );
    setCashbackAmountTouched(false);
    setPreviewCandidate(null);
    setShowHashForm(false);
    setImportHashes([]);
    setHashError(null);
    setHashSuccess(null);
    setError(null);
    setHydratedKey("new");
    setCreateAsCopy(true);
  }

  useEffect(() => {
    if (!open || !form.cashback_category_id || !cashbackCategoriesQuery.data) return;
    const expectedKey = transaction && !createAsCopy ? transaction.id : "new";
    if (hydratedKey !== expectedKey) return;
    const stillValid = cashbackCategoriesQuery.data.some(
      (category) => String(category.id) === form.cashback_category_id
    );
    if (!stillValid) {
      setCashbackAmountTouched(false);
      setForm((prev) => ({ ...prev, cashback_category_id: "", cashback_amount: "" }));
    }
  }, [
    open,
    form.cashback_category_id,
    cashbackCategoriesQuery.data,
    hydratedKey,
    transaction,
    createAsCopy,
  ]);

  useEffect(() => {
    if (!open || cashbackAmountTouched) return;
    const expectedKey = transaction && !createAsCopy ? transaction.id : "new";
    // Wait until load/copy wrote this session's form — otherwise a stale draft
    // from the previous edit can overwrite the newly loaded row's cashback.
    if (hydratedKey !== expectedKey) return;
    // Refund clawback is manual only — auto-compute would treat the refund
    // amount like a purchase and show the full expense cashback as a pill.
    if (form.type !== "expense") return;
    // Don't compute against a stale/other-month rates payload.
    if (!cashbackRatesQuery.isSuccess) return;
    if (!form.cashback_category_id || !form.amount || !selectedAccount) {
      if (!form.cashback_category_id && form.cashback_amount !== "") {
        setForm((prev) => ({ ...prev, cashback_amount: "" }));
      }
      return;
    }
    const rate = cashbackRatesQuery.data?.find(
      (row) => String(row.cashback_category_id) === form.cashback_category_id
    );
    const percent = rate ? Number(rate.percent) : 0;
    const computed = computeCashbackAmount(Number(form.amount), percent, selectedAccount.cashback_rounding);
    const next = String(computed);
    if (form.cashback_amount !== next) {
      setForm((prev) => ({ ...prev, cashback_amount: next }));
    }
  }, [
    open,
    cashbackAmountTouched,
    hydratedKey,
    createAsCopy,
    transaction,
    form.type,
    form.cashback_category_id,
    form.amount,
    form.cashback_amount,
    form.account_id,
    form.date,
    selectedAccount,
    cashbackRatesQuery.data,
    cashbackRatesQuery.isSuccess,
  ]);

  const kindCategories = (categories ?? []).filter((category) =>
    form.type === "income" ? category.kind === "income" : category.kind === "expense"
  );
  // Subcategories are listed right under their parent (not scattered by
  // name) so the hierarchy set up on the Categories page reads the same way
  // here.
  const relevantCategories = buildHierarchicalCategories(kindCategories, language);

  const isSaving = createTransaction.isPending || updateTransaction.isPending;

  function updateSplitRow(key: string, patch: Partial<SplitRowState>) {
    setSplitRows((prev) => prev.map((row) => (row.key === key ? { ...row, ...patch } : row)));
  }

  function addSplitRow() {
    setSplitRows((prev) => [...prev, emptySplitRow(form.category_id)]);
  }

  function removeSplitRow(key: string) {
    setSplitRows((prev) => (prev.length <= 2 ? prev : prev.filter((row) => row.key !== key)));
  }

  const isSplitEditingNow = form.type !== "transfer" && splitMode;
  const splitAllocatedCents = splitRows.reduce((sum, row) => sum + toCents(row.amount), 0);
  const splitRemainingCents = toCents(form.amount) - splitAllocatedCents;

  // The category select becomes the split's "base" category while
  // splitting — restricted to top-level categories — and each split row can
  // only pick that base itself or one of its direct children (see
  // routes/transactions.py's _build_splits: a split's categories always
  // share one parent).
  const topLevelCategories = relevantCategories.filter((category) => !category.indented);
  const baseChildCategories = kindCategories.filter((category) => category.parent_id === Number(form.category_id));
  const categorySelectOptions = splitMode ? topLevelCategories : relevantCategories;

  function toggleSplitMode() {
    setSplitMode((prev) => {
      const next = !prev;
      if (next) {
        const current = relevantCategories.find((category) => String(category.id) === form.category_id);
        const baseId = current?.parent_id ? String(current.parent_id) : form.category_id;
        if (current?.parent_id) {
          setForm((f) => ({ ...f, category_id: baseId }));
        }
        setSplitRows([emptySplitRow(baseId), emptySplitRow(baseId)]);
      }
      return next;
    });
  }

  function handleBaseCategoryChange(value: string) {
    setForm((prev) => ({ ...prev, category_id: value }));
    if (splitMode) setSplitRows([emptySplitRow(value), emptySplitRow(value)]);
  }

  async function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    setError(null);

    if (!form.account_id) {
      setError(t("transactions.form.errorSelectAccount"));
      return;
    }
    if (form.type === "transfer" && !form.transfer_account_id) {
      setError(t("transactions.form.errorSelectDestination"));
      return;
    }
    if (form.type === "transfer" && form.transfer_account_id === form.account_id) {
      setError(t("transactions.form.errorSameAccount"));
      return;
    }
    if (form.type === "refund" && refundAllocations.length === 0) {
      setError(t("transactions.form.errorRefundOf"));
      return;
    }
    if (form.type === "refund") {
      const allocCents = refundAllocations.reduce((sum, row) => sum + toCents(row.amount), 0);
      if (refundAllocations.some((row) => !row.amount || Number(row.amount) <= 0)) {
        setError(t("transactions.form.errorRefundOf"));
        return;
      }
      if (allocCents > toCents(form.amount)) {
        setError(t("transactions.form.errorRefundAllocSum"));
        return;
      }
    }

    // Undefined -> leave the transaction's existing splits untouched on
    // update, and create a normal single-category transaction. [] -> clears
    // splits that used to be there (the user turned split mode off, or
    // switched the transaction to a transfer, which can't carry splits).
    let splits: TransactionSplitInput[] | undefined;
    if (isSplitEditingNow) {
      if (!form.category_id) {
        setError(t("transactions.form.errorSplitNoBaseCategory"));
        return;
      }
      const filledRows = splitRows.filter((row) => row.category_id || row.amount);
      if (filledRows.length < 2) {
        setError(t("transactions.form.errorSplitMinRows"));
        return;
      }
      if (filledRows.some((row) => !row.category_id || !row.amount || Number(row.amount) <= 0)) {
        setError(t("transactions.form.errorSplitIncomplete"));
        return;
      }
      const allocatedCents = filledRows.reduce((sum, row) => sum + toCents(row.amount), 0);
      if (allocatedCents !== toCents(form.amount)) {
        setError(t("transactions.form.errorSplitMismatch"));
        return;
      }
      splits = filledRows.map((row) => ({
        category_id: Number(row.category_id),
        amount: row.amount,
        note: row.note || null,
      }));
    } else if (!createAsCopy && transaction && transaction.splits.length > 0) {
      splits = [];
    }

    const occurred_at = toOccurredAtIso(form.date, form.time || "00:00");
    const payload: TransactionInput = {
      type: form.type,
      account_id: Number(form.account_id),
      category_id:
        form.type === "transfer" || form.type === "refund" || (splits && splits.length > 0)
          ? null
          : form.category_id
            ? Number(form.category_id)
            : null,
      transfer_account_id: form.type === "transfer" ? Number(form.transfer_account_id) : null,
      refund_of_transaction_id:
        form.type === "refund" && refundAllocations[0]
          ? refundAllocations[0].expense_transaction_id
          : null,
      refund_allocations:
        form.type === "refund"
          ? refundAllocations.map((row) => ({
              expense_transaction_id: row.expense_transaction_id,
              amount: row.amount,
            }))
          : null,
      amount: form.amount,
      transfer_amount: form.type === "transfer" && form.transfer_amount ? form.transfer_amount : null,
      exchange_rate: form.type === "transfer" && form.exchange_rate ? form.exchange_rate : null,
      fee_amount: form.type === "transfer" ? form.fee_amount || "0" : "0",
      cashback_category_id:
        form.type === "expense" || form.type === "refund"
          ? form.cashback_category_id
            ? Number(form.cashback_category_id)
            : null
          : null,
      cashback_amount:
        (form.type === "expense" || form.type === "refund") && form.cashback_amount !== ""
          ? form.cashback_amount
          : null,
      description: form.description,
      merchant: form.merchant || null,
      notes: form.notes || null,
      date: form.date,
      occurred_at,
      tag_ids: tags.map((tag) => tag.id),
      splits,
    };

    const isCreating = createAsCopy || !transaction;
    try {
      if (!isCreating && transaction) {
        await updateTransaction.mutateAsync({ id: transaction.id, input: payload });
      } else {
        await createTransaction.mutateAsync(payload);
        writeLastDefaults(payload.account_id, payload.type);
      }
      onClose();
    } catch {
      setError(t("transactions.form.saveError"));
    }
  }

  const showCopyButton =
    Boolean(transaction) && !createAsCopy && form.type !== "transfer";
  const showSuggestButton =
    form.type !== "transfer" && form.description.trim().length > 0;

  async function handleSuggestFromHistory() {
    if (!showSuggestButton) return;
    setSuggestOpen(true);
    setSuggestLoading(true);
    setSuggestions(null);
    try {
      const result = await suggestFromHistory({
        description: form.description,
        type: form.type,
        accountId: form.account_id ? Number(form.account_id) : null,
        date: form.date,
        excludeId: createAsCopy ? null : transaction?.id ?? null,
      });
      setSuggestions(result);
    } catch {
      setSuggestions({ category: null, cashback: null });
    } finally {
      setSuggestLoading(false);
    }
  }

  function applyHistorySuggestions() {
    if (!suggestions) return;
    const categorySuggestion = suggestions.category;
    const cashbackSuggestion = suggestions.cashback;

    if (categorySuggestion) {
      if (categorySuggestion.splits.length > 0) {
        const firstCat = (categories ?? []).find(
          (category) => category.id === categorySuggestion.splits[0]?.category_id,
        );
        const baseId = firstCat ? (firstCat.parent_id ?? firstCat.id) : null;
        const amounts = proportionalSplitAmounts(
          categorySuggestion.splits.map((split) => split.amount),
          form.amount,
        );
        setForm((prev) => ({
          ...prev,
          category_id: baseId != null ? String(baseId) : "",
          cashback_category_id: cashbackSuggestion
            ? String(cashbackSuggestion.cashback_category_id)
            : prev.cashback_category_id,
        }));
        setSplitMode(true);
        setSplitRows(
          categorySuggestion.splits.map((split, index) => ({
            key: generateRowKey(),
            category_id: String(split.category_id),
            amount: amounts[index] ?? "0.00",
            note: split.note ?? "",
          })),
        );
      } else {
        setForm((prev) => ({
          ...prev,
          category_id:
            categorySuggestion.category_id != null ? String(categorySuggestion.category_id) : "",
          cashback_category_id: cashbackSuggestion
            ? String(cashbackSuggestion.cashback_category_id)
            : prev.cashback_category_id,
        }));
        setSplitMode(false);
        setSplitRows([emptySplitRow(), emptySplitRow()]);
      }
    } else if (cashbackSuggestion) {
      setForm((prev) => ({
        ...prev,
        cashback_category_id: String(cashbackSuggestion.cashback_category_id),
      }));
    }

    if (cashbackSuggestion) {
      setCashbackAmountTouched(false);
    }
    setSuggestOpen(false);
    setSuggestions(null);
  }

  function suggestCategoryLabel(): string {
    if (!suggestions?.category) return "—";
    const source = suggestions.category.source;
    if (suggestions.category.splits.length > 0) {
      return suggestions.category.splits
        .map((split) => {
          const cat = (categories ?? []).find((c) => c.id === split.category_id) ?? source.splits.find((s) => s.category_id === split.category_id)?.category;
          return cat ? translateCategoryName(cat.name) : "?";
        })
        .join(" + ");
    }
    if (source.category) return categoryPath(source.category, categories);
    return "—";
  }

  function suggestCashbackLabel(): string {
    if (!suggestions?.cashback) return "—";
    const fromSource = suggestions.cashback.source.cashback_category?.name;
    if (fromSource) return fromSource;
    const fromList = cashbackCategoriesQuery.data?.find(
      (category) => category.id === suggestions.cashback!.cashback_category_id,
    );
    return fromList?.name ?? "—";
  }

  return (
    <>
    <Dialog
      open={open}
      onClose={onClose}
      closeOnOverlayClick={false}
      title={
        transaction && !createAsCopy
          ? transaction.import_log_id != null
            ? t("transactions.form.editTitleWithImport", {
                id: transaction.id,
                importBrace: `{${transaction.import_log_id}}`,
              })
            : t("transactions.form.editTitle", { id: transaction.id })
          : t("transactions.form.newTitle")
      }
    >
      <form onSubmit={handleSubmit} className="space-y-3">
        <div>
          <Label htmlFor="account">{t("transactions.form.accountLabel")}</Label>
          <Select
            id="account"
            required
            value={form.account_id}
            onChange={(event) => {
              setCashbackAmountTouched(false);
              setForm((prev) => ({
                ...prev,
                account_id: event.target.value,
                cashback_category_id: "",
                cashback_amount: "",
              }));
            }}
          >
            <option value="" disabled>
              {t("transactions.form.selectAccount")}
            </option>
            {accounts?.map((account) => (
              <option key={account.id} value={account.id}>
                {account.name} ({account.currency})
              </option>
            ))}
          </Select>
        </div>

        <div>
          <Label htmlFor="type">{t("transactions.form.typeLabel")}</Label>
          <Select
            id="type"
            value={form.type}
            onChange={(event) => {
              const nextType = event.target.value as TransactionType;
              // Any type change drops cashback — income→refund used to keep
              // fields empty but re-enable auto-compute, which then filled the
              // refund with a positive "purchase" cashback pill.
              setForm((prev) => ({
                ...prev,
                type: nextType,
                category_id: "",
                cashback_category_id: "",
                cashback_amount: "",
              }));
              setCashbackAmountTouched(false);
              if (nextType === "transfer" || nextType === "refund") setSplitMode(false);
            }}
          >
            <option value="expense">{t("transactions.form.typeExpense")}</option>
            <option value="income">{t("transactions.form.typeIncome")}</option>
            <option value="transfer">{t("transactions.form.typeTransfer")}</option>
            <option value="refund">{t("transactions.refund")}</option>
          </Select>
        </div>

        <div className="grid grid-cols-2 gap-3">
          <div>
            <Label htmlFor="amount">{t("transactions.form.amountLabel")}</Label>
            <Input
              id="amount"
              type="number"
              step="0.01"
              min="0.01"
              required
              value={form.amount}
              onChange={(event) => setForm((prev) => ({ ...prev, amount: event.target.value }))}
            />
          </div>
          <div>
            <Label htmlFor="date">{t("transactions.form.dateLabel")}</Label>
            <Input
              id="date"
              type="date"
              required
              value={form.date}
              onChange={(event) => {
                // Month of the date drives cashback rates — recompute amount.
                setCashbackAmountTouched(false);
                setForm((prev) => ({ ...prev, date: event.target.value }));
              }}
            />
          </div>
        </div>

        <div>
          <Label htmlFor="time">{t("transactions.form.timeLabel")}</Label>
          <Input
            id="time"
            type="time"
            value={form.time}
            onChange={(event) => setForm((prev) => ({ ...prev, time: event.target.value }))}
          />
        </div>

        {form.type === "transfer" && (
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            <div>
              <Label htmlFor="transfer_amount">{t("transactions.form.transferAmountLabel")}</Label>
              <Input
                id="transfer_amount"
                type="number"
                step="0.01"
                min="0.01"
                value={form.transfer_amount}
                placeholder={form.amount}
                onChange={(event) => setForm((prev) => ({ ...prev, transfer_amount: event.target.value }))}
              />
            </div>
            <div>
              <Label htmlFor="exchange_rate">{t("transactions.form.exchangeRateLabel")}</Label>
              <Input
                id="exchange_rate"
                type="number"
                step="0.00000001"
                min="0"
                value={form.exchange_rate}
                onChange={(event) => setForm((prev) => ({ ...prev, exchange_rate: event.target.value }))}
              />
            </div>
            <div>
              <Label htmlFor="fee_amount">{t("transactions.form.feeAmountLabel")}</Label>
              <Input
                id="fee_amount"
                type="number"
                step="0.01"
                min="0"
                value={form.fee_amount}
                onChange={(event) => setForm((prev) => ({ ...prev, fee_amount: event.target.value }))}
              />
            </div>
          </div>
        )}

        {form.type === "refund" && (
          <div>
            <Label htmlFor="refund_of">{t("transactions.form.refundOfLabel")}</Label>
            <RefundOfPicker
              rows={refundAllocations}
              refundAmount={form.amount}
              onChange={setRefundAllocations}
              onOpenLinked={onOpenTransaction}
            />
          </div>
        )}

        {(form.type === "expense" || form.type === "refund") && selectedAccount?.type !== "cash" && (
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div>
              <Label htmlFor="cashback_category">{t("transactions.form.cashbackCategoryLabel")}</Label>
              <Select
                id="cashback_category"
                value={form.cashback_category_id}
                onChange={(event) => {
                  setCashbackAmountTouched(false);
                  setForm((prev) => ({ ...prev, cashback_category_id: event.target.value }));
                }}
              >
                <option value="">{t("transactions.form.cashbackCategoryNone")}</option>
                {cashbackCategoryOptions.map((category) => (
                  <option key={category.id} value={category.id}>
                    {category.name}
                  </option>
                ))}
              </Select>
            </div>
            <div>
              <Label htmlFor="cashback_amount">
                {form.type === "refund"
                  ? t("transactions.form.cashbackAmountLabel")
                  : t("transactions.form.cashbackAmountExpenseLabel")}
              </Label>
              <Input
                id="cashback_amount"
                type="number"
                step="0.01"
                value={form.cashback_amount}
                onChange={(event) => {
                  setCashbackAmountTouched(true);
                  setForm((prev) => ({ ...prev, cashback_amount: event.target.value }));
                }}
              />
            </div>
          </div>
        )}

        <div>
          <Label htmlFor="description">{t("transactions.form.descriptionLabel")}</Label>
          <Input
            id="description"
            required
            placeholder={t("transactions.form.descriptionPlaceholder")}
            value={form.description}
            onChange={(event) => setForm((prev) => ({ ...prev, description: event.target.value }))}
          />
        </div>

        {form.type === "transfer" ? (
          <div>
            <Label htmlFor="transfer_account">{t("transactions.form.transferAccountLabel")}</Label>
            <Select
              id="transfer_account"
              required
              value={form.transfer_account_id}
              onChange={(event) => setForm((prev) => ({ ...prev, transfer_account_id: event.target.value }))}
            >
              <option value="" disabled>
                {t("transactions.form.selectAccount")}
              </option>
              {accounts
                ?.filter((account) => String(account.id) !== form.account_id)
                .map((account) => (
                  <option key={account.id} value={account.id}>
                    {account.name} ({account.currency})
                  </option>
                ))}
            </Select>
          </div>
        ) : form.type === "refund" ? null : (
          <div>
            <div className="flex items-center justify-between">
              <Label htmlFor="category">{t("transactions.form.categoryLabel")}</Label>
              <button
                type="button"
                className="mb-1 text-xs text-series-1 hover:underline"
                onClick={toggleSplitMode}
              >
                {splitMode ? t("transactions.form.splitToggleOff") : t("transactions.form.splitToggle")}
              </button>
            </div>

            <Select
              id="category"
              value={form.category_id}
              onChange={(event) => handleBaseCategoryChange(event.target.value)}
            >
              <option value="">{t("transactions.form.noCategory")}</option>
              {categorySelectOptions.map((category) => (
                <option key={category.id} value={category.id}>
                  {category.indented ? `    ↳ ` : ""}
                  {translateCategoryName(category.name)}
                </option>
              ))}
            </Select>

            {splitMode && (
              <div className="mt-2 space-y-2">
                {!form.category_id ? (
                  <p className="text-xs text-text-muted">{t("transactions.form.splitHint")}</p>
                ) : baseChildCategories.length === 0 ? (
                  <p className="text-xs text-text-muted">{t("transactions.form.splitNoChildren")}</p>
                ) : (
                  <p className="text-xs text-text-muted">{t("transactions.form.splitHint")}</p>
                )}
                {splitRows.map((row) => (
                  <div key={row.key} className="space-y-1.5 rounded-lg border border-border bg-surface-1 p-2">
                    <div className="flex flex-col gap-1.5 sm:flex-row sm:items-center sm:gap-2">
                      <Select
                        aria-label={t("transactions.form.splitCategoryPlaceholder")}
                        className="sm:flex-1"
                        value={row.category_id}
                        disabled={!form.category_id}
                        onChange={(event) => updateSplitRow(row.key, { category_id: event.target.value })}
                      >
                        <option value="" disabled>
                          {t("transactions.form.splitCategoryPlaceholder")}
                        </option>
                        {form.category_id && (
                          <option value={form.category_id}>{t("transactions.form.splitDirectOption")}</option>
                        )}
                        {baseChildCategories.map((category) => (
                          <option key={category.id} value={category.id}>
                            {translateCategoryName(category.name)}
                          </option>
                        ))}
                      </Select>
                      <div className="flex items-center gap-1.5">
                        <Input
                          type="number"
                          step="0.01"
                          min="0.01"
                          className="w-24"
                          placeholder={t("transactions.form.amountLabel")}
                          value={row.amount}
                          onChange={(event) => updateSplitRow(row.key, { amount: event.target.value })}
                        />
                        <button
                          type="button"
                          aria-label={t("transactions.form.splitRemoveRow")}
                          onClick={() => removeSplitRow(row.key)}
                          disabled={splitRows.length <= 2}
                          className="shrink-0 rounded-md p-1.5 text-text-muted hover:bg-surface-2 hover:text-danger disabled:opacity-30"
                        >
                          <X size={15} />
                        </button>
                      </div>
                    </div>
                    <Input
                      className="text-xs"
                      placeholder={t("transactions.form.splitNotePlaceholder")}
                      value={row.note}
                      onChange={(event) => updateSplitRow(row.key, { note: event.target.value })}
                    />
                  </div>
                ))}

                <div className="flex items-center justify-between gap-2">
                  <button
                    type="button"
                    onClick={addSplitRow}
                    className="flex items-center gap-1 rounded-md py-1 text-xs text-series-1 hover:underline"
                  >
                    <Plus size={14} />
                    {t("transactions.form.splitAddRow")}
                  </button>
                  <p className={`text-xs ${splitRemainingCents === 0 ? "text-success" : "text-text-muted"}`}>
                    {splitRemainingCents > 0
                      ? t("transactions.form.splitRemainingLabel", {
                          amount: formatCurrency(splitRemainingCents / 100),
                        })
                      : splitRemainingCents < 0
                        ? t("transactions.form.splitOverAllocatedLabel", {
                            amount: formatCurrency(Math.abs(splitRemainingCents) / 100),
                          })
                        : t("transactions.form.splitFullyAllocatedLabel")}
                  </p>
                </div>
              </div>
            )}
          </div>
        )}

        <div>
          <Label htmlFor="merchant">{t("transactions.form.merchantLabel")}</Label>
          <Input
            id="merchant"
            value={form.merchant}
            onChange={(event) => setForm((prev) => ({ ...prev, merchant: event.target.value }))}
          />
        </div>

        <div>
          <Label htmlFor="notes">{t("transactions.form.notesLabel")}</Label>
          {/* Matches the server's max_length on notes — without it an overlong
              note only fails on save, as an untranslated 422. */}
          <Input
            id="notes"
            maxLength={2000}
            value={form.notes}
            onChange={(event) => setForm((prev) => ({ ...prev, notes: event.target.value }))}
          />
        </div>

        <div>
          <Label htmlFor="transaction-tags">{t("transactions.form.tagsLabel")}</Label>
          <TagInput value={tags} onChange={setTags} />
        </div>

        {transaction && !createAsCopy && form.type === "transfer" && (
          <div className="space-y-2 rounded-md border border-border p-3">
            <p className="text-xs font-medium text-text-secondary">{t("transactions.form.importHashesTitle")}</p>
            <p className="text-xs text-text-muted">{t("transactions.form.importHashesHint")}</p>
            {importHashes.length === 0 ? (
              <p className="text-xs text-text-muted">{t("transactions.form.importHashesEmpty")}</p>
            ) : (
              <ul className="space-y-1 text-xs text-text-secondary">
                {importHashes.map((row) => {
                  const accountName =
                    accounts?.find((account) => account.id === row.account_id)?.name ??
                    String(row.account_id);
                  return (
                    <li key={`${row.account_id}:${row.import_hash}`} className="truncate font-mono">
                      {t("transactions.form.importHashShort", {
                        account: accountName,
                        hash: row.import_hash.slice(0, 12),
                      })}
                    </li>
                  );
                })}
              </ul>
            )}
            {!showHashForm ? (
              <Button type="button" variant="secondary" onClick={() => setShowHashForm(true)}>
                {t("transactions.form.importHashesAdd")}
              </Button>
            ) : (
              <div className="space-y-2 border-t border-border pt-2">
                <div>
                  <Label htmlFor="hash_account">{t("transactions.form.importHashesAccount")}</Label>
                  <Select
                    id="hash_account"
                    value={hashAccountId}
                    onChange={(event) => setHashAccountId(event.target.value)}
                  >
                    <option value={String(transaction.account_id)}>
                      {transaction.account.name}
                    </option>
                    {transaction.transfer_account && (
                      <option value={String(transaction.transfer_account.id)}>
                        {transaction.transfer_account.name}
                      </option>
                    )}
                  </Select>
                </div>
                <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                  <div>
                    <Label htmlFor="hash_date">{t("transactions.form.dateLabel")}</Label>
                    <Input
                      id="hash_date"
                      type="date"
                      value={hashDate}
                      onChange={(event) => setHashDate(event.target.value)}
                    />
                  </div>
                  <div>
                    <Label htmlFor="hash_time">{t("transactions.form.timeLabel")}</Label>
                    <Input
                      id="hash_time"
                      type="time"
                      value={hashTime}
                      onChange={(event) => setHashTime(event.target.value)}
                    />
                  </div>
                </div>
                <div>
                  <Label htmlFor="hash_amount">{t("transactions.form.amountLabel")}</Label>
                  <Input
                    id="hash_amount"
                    type="number"
                    step="0.01"
                    min="0.01"
                    value={hashAmount}
                    onChange={(event) => setHashAmount(event.target.value)}
                  />
                </div>
                <div>
                  <Label htmlFor="hash_description">{t("transactions.form.descriptionLabel")}</Label>
                  <Input
                    id="hash_description"
                    value={hashDescription}
                    onChange={(event) => setHashDescription(event.target.value)}
                  />
                </div>
                <div>
                  <Label htmlFor="hash_merchant">{t("transactions.form.merchantLabel")}</Label>
                  <Input
                    id="hash_merchant"
                    value={hashMerchant}
                    onChange={(event) => setHashMerchant(event.target.value)}
                  />
                </div>
                <div>
                  <Label htmlFor="hash_preset">{t("transactions.form.importHashesPreset")}</Label>
                  <Select
                    id="hash_preset"
                    value={hashPresetId}
                    onChange={(event) => setHashPresetId(event.target.value)}
                  >
                    <option value="">{t("transactions.form.importHashesPresetNone")}</option>
                    {BANK_PRESETS.map((preset) => (
                      <option key={preset.id} value={preset.id}>
                        {preset.label}
                      </option>
                    ))}
                  </Select>
                </div>
                {hashError && <p className="text-sm text-danger">{hashError}</p>}
                {hashSuccess && <p className="text-sm text-success">{hashSuccess}</p>}
                <div className="flex flex-wrap justify-end gap-2">
                  <Button
                    type="button"
                    variant="ghost"
                    onClick={() => {
                      setShowHashForm(false);
                      setHashError(null);
                    }}
                  >
                    {t("common.cancel")}
                  </Button>
                  <Button
                    type="button"
                    disabled={
                      attachImportHashMutation.isPending ||
                      !hashAccountId ||
                      !hashDate ||
                      !hashAmount ||
                      !hashDescription.trim()
                    }
                    onClick={() => {
                      void (async () => {
                        setHashError(null);
                        setHashSuccess(null);
                        try {
                          const occurredAt = toOccurredAtIso(hashDate, hashTime || "00:00");
                          const digest = await computeImportHash({
                            accountId: Number(hashAccountId),
                            date: hashDate,
                            occurredAt,
                            amount: Number(hashAmount).toFixed(2),
                            description: hashDescription.trim(),
                            merchant: hashMerchant.trim() || undefined,
                            presetId: hashPresetId || undefined,
                          });
                          const updated = await attachImportHashMutation.mutateAsync({
                            transactionId: transaction.id,
                            account_id: Number(hashAccountId),
                            import_hash: digest,
                          });
                          setImportHashes(updated.import_hashes ?? []);
                          setHashSuccess(t("transactions.form.importHashesSuccess"));
                          setShowHashForm(false);
                        } catch (err) {
                          if (err instanceof ApiError && err.status === 409) {
                            setHashError(t("transactions.form.importHashesErrorConflict"));
                          } else {
                            setHashError(
                              err instanceof ApiError
                                ? err.message
                                : t("transactions.form.importHashesError"),
                            );
                          }
                        }
                      })();
                    }}
                  >
                    {attachImportHashMutation.isPending
                      ? t("common.saving")
                      : t("transactions.form.importHashesSubmit")}
                  </Button>
                </div>
              </div>
            )}
          </div>
        )}

        {transferMatches.data && transferMatches.data.candidates.length > 0 && (
          <div className="space-y-2 rounded-md border border-border p-3">
            <p className="text-xs font-medium text-text-secondary">{t("transactions.form.mergeHint")}</p>
            {transferMatches.data.candidates.slice(0, 3).map((candidate) => {
              const tx = candidate.transaction;
              return (
                <div key={tx.id} className="flex items-center justify-between gap-2 text-sm">
                  <span className="min-w-0 flex-1">
                    <button
                      type="button"
                      className="block max-w-full truncate text-left font-medium text-text-primary underline-offset-2 hover:underline"
                      onClick={() => setPreviewCandidate(candidate)}
                    >
                      {tx.description}
                    </button>
                    <span className="block truncate text-xs text-text-muted">
                      {tx.account.name} · {formatOccurredAt(tx.occurred_at)} ·{" "}
                      {formatCurrency(tx.amount, tx.account.currency)} · {formatDeltaSeconds(candidate.delta_seconds)}
                    </span>
                  </span>
                  <Button type="button" variant="secondary" onClick={() => setPreviewCandidate(candidate)}>
                    {t("transactions.form.mergeButton")}
                  </Button>
                </div>
              );
            })}
          </div>
        )}

        {error && <p className="text-sm text-danger">{error}</p>}

        <div className="flex items-center justify-between gap-2 pt-2">
          <div className="flex items-center gap-1">
            {showCopyButton && (
              <Button
                type="button"
                variant="ghost"
                className="px-2"
                onClick={handleCopyAsNew}
                aria-label={t("transactions.form.copyAsNew")}
                title={t("transactions.form.copyAsNew")}
              >
                <Copy size={18} />
              </Button>
            )}
            {showSuggestButton && (
              <Button
                type="button"
                variant="ghost"
                className="px-2"
                onClick={() => void handleSuggestFromHistory()}
                aria-label={t("transactions.form.suggestFromHistory")}
                title={t("transactions.form.suggestFromHistory")}
              >
                <Wand2 size={18} />
              </Button>
            )}
          </div>
          <div className="flex justify-end gap-2">
            <Button type="button" variant="ghost" onClick={onClose}>
              {t("common.cancel")}
            </Button>
            <Button type="submit" disabled={isSaving}>
              {isSaving ? t("common.saving") : t("common.save")}
            </Button>
          </div>
        </div>
      </form>
    </Dialog>

      <Dialog
        open={suggestOpen}
        onClose={() => {
          setSuggestOpen(false);
          setSuggestions(null);
        }}
        title={t("transactions.form.suggestTitle")}
        closeOnOverlayClick={false}
      >
        {suggestLoading ? (
          <p className="py-6 text-center text-sm text-text-muted">{t("common.loading")}</p>
        ) : !suggestions || (!suggestions.category && !suggestions.cashback) ? (
          <div className="space-y-4">
            <p className="text-sm text-text-secondary">{t("transactions.form.suggestEmpty")}</p>
            <div className="flex justify-end">
              <Button
                type="button"
                variant="ghost"
                onClick={() => {
                  setSuggestOpen(false);
                  setSuggestions(null);
                }}
              >
                {t("common.close")}
              </Button>
            </div>
          </div>
        ) : (
          <div className="space-y-4">
            <dl className="space-y-2 text-sm">
              <div>
                <dt className="text-xs text-text-muted">{t("transactions.form.categoryLabel")}</dt>
                <dd className="text-text-primary">{suggestCategoryLabel()}</dd>
              </div>
              {(form.type === "expense" || form.type === "refund") && (
                <div>
                  <dt className="text-xs text-text-muted">{t("transactions.form.cashbackCategoryLabel")}</dt>
                  <dd className="text-text-primary">{suggestCashbackLabel()}</dd>
                </div>
              )}
            </dl>
            <div className="flex justify-end gap-2">
              <Button
                type="button"
                variant="ghost"
                onClick={() => {
                  setSuggestOpen(false);
                  setSuggestions(null);
                }}
              >
                {t("common.cancel")}
              </Button>
              <Button type="button" onClick={applyHistorySuggestions}>
                {t("transactions.form.suggestApply")}
              </Button>
            </div>
          </div>
        )}
      </Dialog>

      <Dialog
        open={previewCandidate !== null}
        onClose={() => setPreviewCandidate(null)}
        title={t("transactions.form.mergePreviewTitle")}
      >
        {previewCandidate && (
          <div className="space-y-3 text-sm">
            <dl className="space-y-2">
              <div>
                <dt className="text-xs text-text-muted">{t("transactions.form.mergePreviewDescription")}</dt>
                <dd className="text-text-primary">{previewCandidate.transaction.description}</dd>
              </div>
              <div>
                <dt className="text-xs text-text-muted">{t("transactions.form.mergePreviewAccount")}</dt>
                <dd className="text-text-primary">{previewCandidate.transaction.account.name}</dd>
              </div>
              <div>
                <dt className="text-xs text-text-muted">{t("transactions.form.mergePreviewType")}</dt>
                <dd className="text-text-primary">
                  {t(`transactions.${previewCandidate.transaction.type}` as TranslationKey)}
                </dd>
              </div>
              <div>
                <dt className="text-xs text-text-muted">{t("transactions.form.mergePreviewAmount")}</dt>
                <dd className="text-text-primary tabular-nums">
                  {formatCurrency(
                    previewCandidate.transaction.amount,
                    previewCandidate.transaction.account.currency,
                  )}
                </dd>
              </div>
              <div>
                <dt className="text-xs text-text-muted">{t("transactions.form.mergePreviewDate")}</dt>
                <dd className="text-text-primary">
                  {formatTransactionDate(previewCandidate.transaction.date, true)}
                </dd>
              </div>
              <div>
                <dt className="text-xs text-text-muted">{t("transactions.form.mergePreviewTime")}</dt>
                <dd className="text-text-primary">{formatOccurredAt(previewCandidate.transaction.occurred_at)}</dd>
              </div>
              {previewCandidate.transaction.merchant && (
                <div>
                  <dt className="text-xs text-text-muted">{t("transactions.form.mergePreviewMerchant")}</dt>
                  <dd className="text-text-primary">{previewCandidate.transaction.merchant}</dd>
                </div>
              )}
              {previewCandidate.transaction.notes && (
                <div>
                  <dt className="text-xs text-text-muted">{t("transactions.form.mergePreviewNotes")}</dt>
                  <dd className="whitespace-pre-wrap text-text-primary">{previewCandidate.transaction.notes}</dd>
                </div>
              )}
              <div>
                <dt className="text-xs text-text-muted">{t("transactions.form.mergePreviewDelta")}</dt>
                <dd className="text-text-primary">{formatDeltaSeconds(previewCandidate.delta_seconds)}</dd>
              </div>
            </dl>

            <div className="flex justify-end gap-2 pt-2">
              <Button type="button" variant="ghost" onClick={() => setPreviewCandidate(null)}>
                {t("transactions.form.mergeCancelPreview")}
              </Button>
              <Button
                type="button"
                disabled={mergeTransferMutation.isPending || !transaction}
                onClick={async () => {
                  if (!transaction || !previewCandidate) return;
                  const sourceIsExpense = transaction.type === "expense";
                  await mergeTransferMutation.mutateAsync({
                    source_transaction_id: sourceIsExpense
                      ? transaction.id
                      : previewCandidate.transaction.id,
                    destination_transaction_id: sourceIsExpense
                      ? previewCandidate.transaction.id
                      : transaction.id,
                  });
                  setPreviewCandidate(null);
                  onClose();
                }}
              >
                {t("transactions.form.mergeConfirm")}
              </Button>
            </div>
          </div>
        )}
      </Dialog>
    </>
  );
}
