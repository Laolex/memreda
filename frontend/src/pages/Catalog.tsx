import { useEffect, useState } from "react";
import { Link } from "react-router-dom";

import {
  useAliases,
  useCatalogFindings,
  useCatalogSummary,
  useConversions,
  useIssueCodes,
  useMe,
  useProducts,
  useProductTerms,
  useUnresolved,
} from "../api/hooks";
import type { Product } from "../api/types";
import { useStoreSelection } from "../auth/store-selection";
import { Badge, DemoNotice, Empty, PageHeader, QueryState, SectionTitle } from "../components/ui";
import { formatDecimal, formatKobo, visibleWhitespace } from "../lib/format";
import { ResolveAlias } from "./ResolveAlias";

type Tab = "products" | "checks" | "unresolved";

function useDebounced(value: string, ms: number): string {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const id = setTimeout(() => {
      setDebounced(value);
    }, ms);
    return () => {
      clearTimeout(id);
    };
  }, [value, ms]);
  return debounced;
}

export function CatalogPage() {
  const [tab, setTab] = useState<Tab>("products");
  const me = useMe();
  const summary = useCatalogSummary();
  const findings = useCatalogFindings();
  const { store } = useStoreSelection();
  const unresolved = useUnresolved(store?.id ?? "");

  return (
    <div className="stack">
      <PageHeader eyebrow="Data Workspace" title="Catalog" lede="Products, POS aliases, unit conversions and supplier terms that imports are matched against." />
      {me.data?.data_origin === "demonstration" ? <DemoNotice /> : null}
      <QueryState query={summary} label="Loading catalog summary">
        {(s) => (
          <p className="muted">
            {s.products} products · {s.aliases} aliases · {s.unit_conversions} unit conversions ·{" "}
            {s.suppliers} suppliers · {s.supplier_terms} supplier terms
            {s.products > 0
              ? ` · ${String(s.products_without_alias)} without a POS alias · ${String(s.products_without_supplier_terms)} without supplier terms`
              : ""}
          </p>
        )}
      </QueryState>
      <div className="tabs" role="tablist" aria-label="Catalog sections">
        {(
          [
            ["products", "Products"],
            ["checks", `Catalog checks${findings.data ? ` (${String(findings.data.length)})` : ""}`],
            [
              "unresolved",
              `Import values to resolve${unresolved.data ? ` (${String(unresolved.data.length)})` : ""}`,
            ],
          ] as const
        ).map(([id, label]) => (
          <button
            key={id}
            type="button"
            role="tab"
            aria-selected={tab === id}
            className={tab === id ? "tab active" : "tab"}
            onClick={() => {
              setTab(id);
            }}
          >
            {label}
          </button>
        ))}
      </div>
      {tab === "products" ? <ProductBrowser /> : null}
      {tab === "checks" ? <Checks /> : null}
      {tab === "unresolved" ? <Unresolved /> : null}
    </div>
  );
}

// ---------------------------------------------------------------- products

function ProductBrowser() {
  const [text, setText] = useState("");
  const [limit, setLimit] = useState(50);
  const q = useDebounced(text.trim(), 250);
  const [selected, setSelected] = useState<Product | undefined>();
  const products = useProducts(q, limit);

  return (
    <div className="split">
      <section className="card" aria-label="Products">
        <label className="search">
          <span>Search products</span>
          <input
            type="search"
            placeholder="SKU, name or POS alias"
            value={text}
            onChange={(e) => {
              setText(e.target.value);
              setLimit(50);
            }}
          />
        </label>
        <QueryState
          query={products}
          label="Loading products"
          isEmpty={(list) => list.length === 0}
          empty={
            <Empty title={q ? `No products match “${q}”` : "No products in the catalog"}>
              {q
                ? "Search matches parts of the SKU, name or alias text. It does not guess similar spellings."
                : "Products are created through the API or the seeder."}
            </Empty>
          }
        >
          {(list) => (
            <>
              <table>
                <thead>
                  <tr>
                    <th>SKU</th>
                    <th>Name</th>
                    <th>Base unit</th>
                  </tr>
                </thead>
                <tbody>
                  {list.map((p) => (
                    <tr key={p.id} className={selected?.id === p.id ? "selected" : ""}>
                      <td>
                        <button
                          type="button"
                          className="link"
                          aria-label={`Inspect ${p.sku}`}
                          onClick={() => {
                            setSelected(p);
                          }}
                        >
                          {p.sku}
                        </button>
                      </td>
                      <td>{p.name}</td>
                      <td>{p.base_unit}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {list.length === limit && limit < 500 ? (
                <button
                  type="button"
                  onClick={() => {
                    setLimit((n) => Math.min(n + 100, 500));
                  }}
                >
                  Show more
                </button>
              ) : null}
              {list.length === limit && limit >= 500 ? (
                <p className="warn-text">Showing the first 500. Narrow the search to see others.</p>
              ) : null}
            </>
          )}
        </QueryState>
      </section>
      <section className="card" aria-label="Product details">
        {selected ? (
          <ProductDetail product={selected} />
        ) : (
          <Empty title="Select a product">
            Its aliases, unit conversions and supplier terms appear here.
          </Empty>
        )}
      </section>
    </div>
  );
}

function ProductDetail({ product }: { product: Product }) {
  const aliases = useAliases(product.id);
  const conversions = useConversions(product.id);
  const terms = useProductTerms(product.id);
  return (
    <div className="stack">
      <h3>
        {product.sku} <span className="muted">· {product.name}</span>
      </h3>
      <p>
        Base unit <strong>{product.base_unit}</strong>
        {product.base_unit === "each" ? " (counted in whole units)" : ""}
      </p>

      <SectionTitle>Aliases</SectionTitle>
      <QueryState
        query={aliases}
        isEmpty={(l) => l.length === 0}
        empty={
          <p className="muted">
            No POS aliases. Imports can only match this product by its exact SKU.
          </p>
        }
      >
        {(list) => (
          <table>
            <thead>
              <tr>
                <th>POS system</th>
                <th>Kind</th>
                <th>As entered</th>
                <th>Matched as</th>
              </tr>
            </thead>
            <tbody>
              {list.map((a) => (
                <tr key={a.id}>
                  <td>{a.source_system}</td>
                  <td>{a.kind}</td>
                  <td>
                    <code>{visibleWhitespace(a.value_original)}</code>
                  </td>
                  <td>
                    <code>{a.value_normalized}</code>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </QueryState>

      <SectionTitle>Units and conversions</SectionTitle>
      <QueryState
        query={conversions}
        isEmpty={(l) => l.length === 0}
        empty={
          <p className="muted">
            No conversions. Only quantities in <code>{product.base_unit}</code> can be imported
            for this product.
          </p>
        }
      >
        {(list) => (
          <ul className="plain">
            {list.map((c) => (
              <li key={c.unit}>
                1 {c.unit_label} = <strong>{formatDecimal(c.factor)}</strong> {product.base_unit}
              </li>
            ))}
          </ul>
        )}
      </QueryState>

      <SectionTitle>Supplier terms and lead times</SectionTitle>
      <QueryState
        query={terms}
        isEmpty={(t) => t.terms.length === 0}
        empty={<p className="muted">No supplier terms for this product.</p>}
      >
        {(t) => (
          <>
            <p className="muted">Validity is judged on {t.as_of_date}.</p>
            <table>
              <thead>
                <tr>
                  <th>Supplier</th>
                  <th className="num">Pack ({product.base_unit})</th>
                  <th className="num">Min. order (packs)</th>
                  <th className="num">Pack cost</th>
                  <th>Lead time</th>
                  <th>Valid</th>
                </tr>
              </thead>
              <tbody>
                {t.terms.map((x) => (
                  <tr key={x.id}>
                    <td>
                      {x.supplier_code} <span className="muted">{x.supplier_name}</span>
                    </td>
                    <td className="num">{formatDecimal(x.pack_size_base_qty)}</td>
                    <td className="num">{x.moq_packs}</td>
                    <td className="num">{formatKobo(x.unit_cost_minor)}</td>
                    <td>
                      {x.lead_time_days_min === x.lead_time_days_max
                        ? `${String(x.lead_time_days_min)} days`
                        : `${String(x.lead_time_days_min)}–${String(x.lead_time_days_max)} days`}
                    </td>
                    <td>
                      {x.valid_from} → {x.valid_to ?? "open"}{" "}
                      <Badge
                        tone={x.validity === "current" ? "good" : x.validity === "future" ? "info" : "warn"}
                      >
                        {x.validity}
                      </Badge>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </>
        )}
      </QueryState>
    </div>
  );
}

// ---------------------------------------------------------------- checks

function Checks() {
  const findings = useCatalogFindings();
  return (
    <section className="card">
      <p className="muted">
        Structural gaps in the catalog. They are information, not errors: nothing here blocks an
        import. Errors found while validating a file are shown under “Import values to resolve”
        and in the import review.
      </p>
      <QueryState
        query={findings}
        label="Checking catalog"
        isEmpty={(l) => l.length === 0}
        empty={<Empty title="No catalog gaps found" />}
      >
        {(list) => (
          <table>
            <thead>
              <tr>
                <th>Severity</th>
                <th>Item</th>
                <th>Finding</th>
              </tr>
            </thead>
            <tbody>
              {list.map((f) => (
                <tr key={`${f.code}-${f.entity_id}`}>
                  <td>
                    <Badge tone={f.severity === "warning" ? "warn" : "info"}>{f.severity}</Badge>
                  </td>
                  <td>
                    <code>{f.label}</code> <span className="muted">({f.entity_type})</span>
                  </td>
                  <td>{f.message}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </QueryState>
    </section>
  );
}

function Unresolved() {
  const { store } = useStoreSelection();
  const unresolved = useUnresolved(store?.id ?? "");
  const codes = useIssueCodes();
  const title = (code: string) => codes.data?.find((c) => c.code === code)?.title ?? code;
  return (
    <section className="card">
      <p className="muted">
        Values found while validating files that are not committed yet, which the catalog could
        not resolve. Add an alias, then validate the file again.
      </p>
      <QueryState
        query={unresolved}
        label="Loading unresolved values"
        isEmpty={(l) => l.length === 0}
        empty={<Empty title="Nothing to resolve">Every value in pending files matched the catalog.</Empty>}
      >
        {(list) => (
          <table>
            <thead>
              <tr>
                <th>Value in file</th>
                <th>Problem</th>
                <th className="num">Rows</th>
                <th>File</th>
                <th>Fix</th>
              </tr>
            </thead>
            <tbody>
              {list.map((u) => {
                const batchId = u.batch_ids[0];
                return (
                  <tr key={`${u.code}-${u.raw_value ?? ""}-${u.column ?? ""}`}>
                    <td>
                      <code>{visibleWhitespace(u.raw_value ?? "")}</code>{" "}
                      <span className="muted">in {u.column ?? "?"}</span>
                    </td>
                    <td>{title(u.code)}</td>
                    <td className="num">{u.occurrences}</td>
                    <td>{batchId ? <Link to={`/import/${batchId}`}>Open file</Link> : "—"}</td>
                    <td>
                      {u.code === "unknown_product" && batchId && u.raw_value ? (
                        <ResolveAlias value={u.raw_value} batchId={batchId} />
                      ) : (
                        <span className="muted">Add the missing unit conversion in the catalog API.</span>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </QueryState>
    </section>
  );
}
