import type { Metadata } from "next";
import { Suspense } from "react";
import { Loading } from "@/components/ui";
import { CallDetailView } from "./call-detail-view";

export const metadata: Metadata = { title: "Call detail" };

export default function Page() {
  return (
    <Suspense fallback={<Loading />}>
      <CallDetailView />
    </Suspense>
  );
}
