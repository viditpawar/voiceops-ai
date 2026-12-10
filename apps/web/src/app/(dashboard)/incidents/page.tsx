import type { Metadata } from "next";
import { Suspense } from "react";
import { Loading } from "@/components/ui";
import { IncidentsView } from "./incidents-view";

export const metadata: Metadata = { title: "Incidents" };

export default function Page() {
  return (
    <Suspense fallback={<Loading />}>
      <IncidentsView />
    </Suspense>
  );
}
