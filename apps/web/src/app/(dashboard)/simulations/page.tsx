import type { Metadata } from "next";
import { Suspense } from "react";
import { Loading } from "@/components/ui";
import { SimulationsView } from "./simulations-view";

export const metadata: Metadata = { title: "Simulation lab" };

export default function Page() {
  return (
    <Suspense fallback={<Loading />}>
      <SimulationsView />
    </Suspense>
  );
}
