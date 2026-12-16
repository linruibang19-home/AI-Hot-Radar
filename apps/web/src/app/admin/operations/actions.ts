"use server";

import { revalidatePath } from "next/cache";
import { fetchOperationsOverview } from "@/features/operations/overview-api";

export async function retryOverview(): Promise<void> {
  await fetchOperationsOverview({ retry: true });
  revalidatePath("/admin/operations");
}
