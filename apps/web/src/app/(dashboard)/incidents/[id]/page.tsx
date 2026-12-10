import type { Metadata } from "next";
import { Suspense } from "react";
import { Loading } from "@/components/ui";
import { IncidentDetailView } from "./incident-detail-view";

export const metadata: Metadata = { title: "Incident" };

export default function Page() {
  return (
    <Suspense fallback={<Loading />}>
      <IncidentDetailView />
    </Suspense>
  );
}
