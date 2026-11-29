import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { BrowserRouter, Route, Routes } from "react-router-dom";

import { retryPolicy } from "./api/hooks";
import { StoreSelectionProvider } from "./auth/store-selection";
import { useToken } from "./auth/session";
import { Shell } from "./components/Shell";
import { CatalogPage } from "./pages/Catalog";
import { CommandCenter } from "./pages/CommandCenter";
import { ForecastPage } from "./pages/Forecast";
import { HistoryPage } from "./pages/History";
import { ImportPage } from "./pages/Import";
import { QualityPage } from "./pages/Quality";
import { SignIn } from "./pages/SignIn";

export function makeQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: { retry: retryPolicy, refetchOnWindowFocus: false, staleTime: 5_000 },
    },
  });
}

function Authenticated() {
  const token = useToken();
  if (!token) return <SignIn />;
  return (
    <StoreSelectionProvider>
      <Routes>
        <Route element={<Shell />}>
          <Route index element={<CommandCenter />} />
          <Route path="catalog" element={<CatalogPage />} />
          <Route path="import" element={<ImportPage />} />
          <Route path="import/:batchId" element={<ImportPage />} />
          <Route path="quality" element={<QualityPage />} />
          <Route path="history" element={<HistoryPage />} />
          <Route path="history/:batchId" element={<HistoryPage />} />
          <Route path="forecast" element={<ForecastPage />} />
          <Route path="*" element={<p className="page">Page not found.</p>} />
        </Route>
      </Routes>
    </StoreSelectionProvider>
  );
}

export function App({ client = makeQueryClient() }: { client?: QueryClient }) {
  return (
    <QueryClientProvider client={client}>
      <BrowserRouter>
        <Authenticated />
      </BrowserRouter>
    </QueryClientProvider>
  );
}
