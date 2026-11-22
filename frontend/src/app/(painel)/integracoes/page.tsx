import type { Metadata } from "next";
import { Suspense } from "react";

import { Loading } from "@/components/ui";

import { IntegrationsView } from "./integrations-view";

export const metadata: Metadata = { title: "Integrações" };

export default function Page() {
  return (
    <Suspense fallback={<Loading />}>
      <IntegrationsView />
    </Suspense>
  );
}
