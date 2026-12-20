"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";

/** Legacy route consolidated into /face-registration. */
export default function LegacyUserEnrollRedirectPage() {
  const router = useRouter();
  useEffect(() => {
    router.replace("/face-registration");
  }, [router]);
  return null;
}
