import { Shell } from "@/components/shell";

export default function DashboardLayout({ children }: LayoutProps<"/">) {
  return <Shell>{children}</Shell>;
}
