import type { Metadata } from "next";
import { Suspense } from "react";
import { Loading } from "@/components/ui";
import { FinOpsView } from "./finops-view";

export const metadata: Metadata = { title: "FinOps" };

export default function Page() {
  return (
    <Suspense fallback={<Loading />}>
      <FinOpsView />
    </Suspense>
  );
}
