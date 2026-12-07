import fs from "node:fs/promises";
import path from "node:path";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

const headers = { "Cache-Control": "private, no-store" };

export async function GET(request: Request) {
  const candidates = [
    path.join(process.cwd(), "public", "creditscope-report.pbit"),
    path.join(process.cwd(), "public", "creditscope-report.pbix"),
  ];
  let foundPath: string | null = null;
  for (const candidate of candidates) {
    try {
      const stat = await fs.stat(candidate);
      if (stat.isFile()) {
        foundPath = candidate;
        break;
      }
    } catch {
      // Not present
    }
  }
  const url = new URL(request.url);
  if (url.searchParams.get("check") === "1") {
    return Response.json(
      {
        available: Boolean(foundPath),
        filename: foundPath ? path.basename(foundPath) : null,
      },
      { headers }
    );
  }
  if (!foundPath) {
    return Response.json(
      {
        error:
          "No Power BI template (creditscope-report.pbit) is bundled yet. Export one from Power BI Desktop into credit-monitor-web/public/creditscope-report.pbit.",
      },
      { status: 404, headers }
    );
  }
  const bytes = await fs.readFile(foundPath);
  const filename = path.basename(foundPath);
  return new Response(bytes, {
    status: 200,
    headers: {
      ...headers,
      "Content-Type": "application/octet-stream",
      "Content-Disposition": `attachment; filename="${filename}"`,
    },
  });
}
