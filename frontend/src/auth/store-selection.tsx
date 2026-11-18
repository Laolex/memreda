import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from "react";

import { useMe, useStores } from "../api/hooks";
import type { Store } from "../api/types";

interface StoreSelection {
  stores: Store[];
  store: Store | undefined;
  select: (id: string) => void;
  loading: boolean;
}

const Context = createContext<StoreSelection | null>(null);

/** The selected store is remembered per tenant in this browser. */
export function StoreSelectionProvider({ children }: { children: ReactNode }) {
  const me = useMe();
  const stores = useStores();
  const tenantId = me.data?.tenant_id ?? "";
  const storageKey = `memreda.store.${tenantId}`;
  const [chosen, setChosen] = useState<string | null>(null);

  const list = useMemo(() => stores.data ?? [], [stores.data]);
  const remembered = tenantId ? localStorage.getItem(storageKey) : null;
  const wanted = chosen ?? remembered;
  const store = list.find((s) => s.id === wanted) ?? list[0];

  const select = useCallback(
    (id: string) => {
      setChosen(id);
      if (tenantId) localStorage.setItem(storageKey, id);
    },
    [storageKey, tenantId],
  );

  const value = useMemo(
    () => ({ stores: list, store, select, loading: me.isPending || stores.isPending }),
    [list, store, select, me.isPending, stores.isPending],
  );
  return <Context.Provider value={value}>{children}</Context.Provider>;
}

export function useStoreSelection(): StoreSelection {
  const value = useContext(Context);
  if (!value) throw new Error("useStoreSelection needs StoreSelectionProvider");
  return value;
}
