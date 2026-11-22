import type { Metadata } from "next";
import { Suspense } from "react";

import { Loading } from "@/components/ui";

import { InsightsView } from "./insights-view";

export const metadata: Metadata = { title: "Insights" };

export default function Page() {
  return (
    <Suspense fallback={<Loading />}>
      <InsightsView />
    </Suspense>
  );
}
