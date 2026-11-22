import type { Metadata } from "next";
import { Suspense } from "react";

import { Loading } from "@/components/ui";

import { CoachView } from "./coach-view";

export const metadata: Metadata = { title: "Coach" };

export default function Page() {
  return (
    <Suspense fallback={<Loading />}>
      <CoachView />
    </Suspense>
  );
}
