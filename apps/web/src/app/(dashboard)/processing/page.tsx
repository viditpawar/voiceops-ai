import type { Metadata } from "next";
import { Suspense } from "react";
import { Loading } from "@/components/ui";
import { ProcessingView } from "./processing-view";

export const metadata: Metadata = { title: "Event processing" };

export default function Page() {
  return (
    <Suspense fallback={<Loading />}>
      <ProcessingView />
    </Suspense>
  );
}
