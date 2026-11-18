import { useState } from "react";

import { useAddAlias, useBatch, useProducts, useProfileFull } from "../api/hooks";
import { ErrorPanel, Loading } from "../components/ui";
import { visibleWhitespace } from "../lib/format";

/** Attach an unmatched source value to a product as a POS alias, so the next validation can
 * resolve it. Nothing is guessed: the person picks the product. */
export function ResolveAlias({
  value,
  batchId,
  onDone,
}: {
  value: string;
  batchId: string;
  onDone?: () => void;
}) {
  const batch = useBatch(batchId);
  const profile = useProfileFull(batch.data?.profile.id);
  const [query, setQuery] = useState("");
  const [productId, setProductId] = useState("");
  const products = useProducts(query, 20);
  const add = useAddAlias();

  if (batch.isPending || profile.isPending) return <Loading label="Loading mapping" />;
  const match = (profile.data?.spec as { product_match?: { by?: string; source_system?: string } } | undefined)
    ?.product_match;
  const system = match?.source_system;
  const kind = match?.by === "name" ? "name" : "code";
  if (!system) {
    return <p className="muted">The mapping profile does not say which POS system this is.</p>;
  }
  const list = products.data ?? [];
  return (
    <form
      className="resolve"
      onSubmit={(event) => {
        event.preventDefault();
        add.mutate(
          { productId, sourceSystem: system, kind, value },
          { onSuccess: onDone },
        );
      }}
    >
      <p className="muted">
        Add <code>{visibleWhitespace(value)}</code> as a {kind} alias in <code>{system}</code> for:
      </p>
      <input
        aria-label={`Search products for ${value}`}
        placeholder="Search SKU, name or alias"
        value={query}
        onChange={(e) => {
          setQuery(e.target.value);
        }}
      />
      <select
        aria-label={`Product for ${value}`}
        value={productId}
        onChange={(e) => {
          setProductId(e.target.value);
        }}
      >
        <option value="">Choose a product…</option>
        {list.map((p) => (
          <option key={p.id} value={p.id}>
            {p.sku} · {p.name}
          </option>
        ))}
      </select>
      <button type="submit" disabled={!productId || add.isPending}>
        {add.isPending ? "Adding…" : "Add alias"}
      </button>
      {add.isError ? <ErrorPanel error={add.error} /> : null}
      {add.isSuccess ? <p className="good-text">Alias added. Validate the file again to use it.</p> : null}
    </form>
  );
}
