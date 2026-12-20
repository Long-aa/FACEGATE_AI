"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";

/** Legacy route consolidated into /users modal workflow. */
export default function LegacyNewUserRedirectPage() {
  const router = useRouter();
  useEffect(() => {
    router.replace("/users");
  }, [router]);
  return null;
}
