"use server";

import { revalidatePath } from "next/cache";
import { fetchSourceOperations } from "@/features/operations/source-operations-api";

export async function retrySourceSnapshot(): Promise<void> {
  await fetchSourceOperations({ retry: true });
  revalidatePath("/admin/operations/sources");
}
