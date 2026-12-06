import { useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { ArrowLeft } from "lucide-react";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/Card";
import { Button } from "@/components/ui/Button";
import { Dialog } from "@/components/ui/Dialog";
import { useMergeTransfer, useTransferSuggestions } from "@/hooks/useTransactions";
import type { TransferSuggestionItem, TransferSuggestionScope } from "@/api/transactions";
import { formatCurrency, formatDeltaSeconds, formatOccurredAt, formatTransactionDate } from "@/lib/format";
import { useTranslation, type TranslationKey } from "@/lib/i18n";

function parseScope(value: string | null): TransferSuggestionScope {
  return value === "all" ? "all" : "import_log";
}

function parseImportLogId(value: string | null): number | null {
  if (value === null || value === "") return null;
  const parsed = Number(value);
  return Number.isInteger(parsed) && parsed > 0 ? parsed : null;
}

export function PossibleTransfersPage() {
  const { t } = useTranslation();
  const [searchParams] = useSearchParams();
  const scope = parseScope(searchParams.get("scope"));
  const importLogId = parseImportLogId(searchParams.get("import_log_id"));
  const suggestionsQuery = useTransferSuggestions(scope, importLogId);
  const mergeTransferMutation = useMergeTransfer();
  const [preview, setPreview] = useState<TransferSuggestionItem | null>(null);
  const [mergeError, setMergeError] = useState<string | null>(null);

  const titleKey: TranslationKey =
    scope === "all" ? "transactions.possibleTransfers.allTitle" : "transactions.possibleTransfers.lastImportTitle";

  const resolvedLogId = suggestionsQuery.data?.import_log_id ?? importLogId;

  const emptyHint = useMemo(() => {
    if (scope === "import_log" && resolvedLogId == null && !suggestionsQuery.isLoading) {
      return t("transactions.possibleTransfers.noImportLogs");
    }
    return t("transactions.possibleTransfers.empty");
  }, [resolvedLogId, scope, suggestionsQuery.isLoading, t]);

  async function confirmMerge(item: TransferSuggestionItem) {
    setMergeError(null);
    try {
      await mergeTransferMutation.mutateAsync({
        source_transaction_id: item.left.id,
        destination_transaction_id: item.right.id,
      });
      setPreview(null);
    } catch {
      setMergeError(t("transactions.possibleTransfers.mergeError"));
    }
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div className="space-y-1">
          <Link
            to="/transactions"
            className="inline-flex items-center gap-1 text-sm text-text-secondary hover:text-text-primary"
          >
            <ArrowLeft size={14} />
            {t("transactions.possibleTransfers.back")}
          </Link>
          <h1 className="text-xl font-semibold text-text-primary sm:text-2xl">{t(titleKey)}</h1>
          {scope === "import_log" && resolvedLogId != null && (
            <p className="text-sm text-text-muted">
              {t("transactions.possibleTransfers.importLogCaption", { id: resolvedLogId })}
            </p>
          )}
        </div>
      </div>

      <Card>
        <CardHeader>
          <CardTitle>{t("transactions.possibleTransfers.listTitle")}</CardTitle>
        </CardHeader>
        <CardContent className="space-y-3">
          {suggestionsQuery.isLoading && (
            <p className="text-sm text-text-muted">{t("common.loading")}</p>
          )}
          {suggestionsQuery.isError && (
            <p className="text-sm text-danger">{t("transactions.possibleTransfers.loadError")}</p>
          )}
          {suggestionsQuery.data && suggestionsQuery.data.suggestions.length === 0 && (
            <p className="text-sm text-text-secondary">{emptyHint}</p>
          )}
          {suggestionsQuery.data?.suggestions.map((item) => (
            <div
              key={`${item.left.id}-${item.right.id}`}
              className="flex flex-col gap-3 rounded-md border border-border p-3 sm:flex-row sm:items-center sm:justify-between"
            >
              <div className="min-w-0 flex-1 space-y-2 text-sm">
                <div className="min-w-0">
                  <p className="truncate font-medium text-text-primary">{item.left.description}</p>
                  <p className="truncate text-xs text-text-muted">
                    {item.left.account.name} · {formatOccurredAt(item.left.occurred_at)} ·{" "}
                    {formatCurrency(item.left.amount, item.left.account.currency)} ·{" "}
                    {t("transactions.expense")}
                  </p>
                </div>
                <div className="min-w-0">
                  <p className="truncate font-medium text-text-primary">{item.right.description}</p>
                  <p className="truncate text-xs text-text-muted">
                    {item.right.account.name} · {formatOccurredAt(item.right.occurred_at)} ·{" "}
                    {formatCurrency(item.right.amount, item.right.account.currency)} ·{" "}
                    {t("transactions.income")} · {formatDeltaSeconds(item.delta_seconds)}
                  </p>
                </div>
              </div>
              <Button
                type="button"
                variant="secondary"
                className="w-full shrink-0 sm:w-auto"
                onClick={() => {
                  setMergeError(null);
                  setPreview(item);
                }}
              >
                {t("transactions.form.mergeButton")}
              </Button>
            </div>
          ))}
        </CardContent>
      </Card>

      <Dialog
        open={preview !== null}
        onClose={() => setPreview(null)}
        title={t("transactions.form.mergePreviewTitle")}
      >
        {preview && (
          <div className="space-y-3 text-sm">
            <dl className="space-y-2">
              <div>
                <dt className="text-xs text-text-muted">{t("transactions.form.mergePreviewDescription")}</dt>
                <dd className="text-text-primary">
                  {preview.left.description} → {preview.right.description}
                </dd>
              </div>
              <div>
                <dt className="text-xs text-text-muted">{t("transactions.form.mergePreviewAccount")}</dt>
                <dd className="text-text-primary">
                  {preview.left.account.name} → {preview.right.account.name}
                </dd>
              </div>
              <div>
                <dt className="text-xs text-text-muted">{t("transactions.form.mergePreviewAmount")}</dt>
                <dd className="text-text-primary tabular-nums">
                  {formatCurrency(preview.left.amount, preview.left.account.currency)}
                </dd>
              </div>
              <div>
                <dt className="text-xs text-text-muted">{t("transactions.form.mergePreviewDate")}</dt>
                <dd className="text-text-primary">
                  {formatTransactionDate(preview.left.date, true)} /{" "}
                  {formatTransactionDate(preview.right.date, true)}
                </dd>
              </div>
              <div>
                <dt className="text-xs text-text-muted">{t("transactions.form.mergePreviewDelta")}</dt>
                <dd className="text-text-primary">{formatDeltaSeconds(preview.delta_seconds)}</dd>
              </div>
            </dl>
            {mergeError && <p className="text-sm text-danger">{mergeError}</p>}
            <div className="flex flex-col-reverse gap-2 pt-2 sm:flex-row sm:justify-end">
              <Button type="button" variant="ghost" className="w-full sm:w-auto" onClick={() => setPreview(null)}>
                {t("transactions.form.mergeCancelPreview")}
              </Button>
              <Button
                type="button"
                className="w-full sm:w-auto"
                disabled={mergeTransferMutation.isPending}
                onClick={() => void confirmMerge(preview)}
              >
                {mergeTransferMutation.isPending ? t("common.saving") : t("transactions.form.mergeConfirm")}
              </Button>
            </div>
          </div>
        )}
      </Dialog>
    </div>
  );
}
