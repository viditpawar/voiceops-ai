import type { Metadata } from "next";
import { Suspense } from "react";
import { Loading } from "@/components/ui";
import { ReliabilityView } from "./reliability-view";

export const metadata: Metadata = { title: "Reliability" };

export default function Page() {
  return (
    <Suspense fallback={<Loading />}>
      <ReliabilityView />
    </Suspense>
  );
}
