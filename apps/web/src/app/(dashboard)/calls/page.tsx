import type { Metadata } from "next";
import { Suspense } from "react";
import { Loading } from "@/components/ui";
import { CallsView } from "./calls-view";

export const metadata: Metadata = { title: "Calls" };

export default function Page() {
  return (
    <Suspense fallback={<Loading />}>
      <CallsView />
    </Suspense>
  );
}
