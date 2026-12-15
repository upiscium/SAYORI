import { Suspense } from "react";
import { Inbox } from "@/components/Inbox";

export default function Home() {
  return (
    <Suspense fallback={null}>
      <Inbox />
    </Suspense>
  );
}
