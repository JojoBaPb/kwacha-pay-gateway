// Load test with k6 (https://k6.io):
//   docker compose up -d
//   k6 run loadtest/payments.js
//   k6 run -e BASE_URL=https://staging.example.com -e ADMIN_TOKEN=... loadtest/payments.js
//
// What it checks: one busy merchant, up to 50 new payments a second, with retries that reuse
// the same Idempotency-Key (like a real client after a timeout). The test FAILS if p95 is
// over 500 ms, more than 1% of requests error, or a retry ever creates a second payment.
import http from "k6/http";
import { check } from "k6";
import { Counter } from "k6/metrics";

const BASE_URL = __ENV.BASE_URL || "http://localhost:8000";
const ADMIN_TOKEN = __ENV.ADMIN_TOKEN || "dev-admin-token";

const doubleCharges = new Counter("double_charges");

export const options = {
  scenarios: {
    payments: {
      executor: "ramping-arrival-rate", // Requests per second, however slow the server gets
      startRate: 5,
      timeUnit: "1s",
      preAllocatedVUs: 50,
      stages: [
        { target: 20, duration: "30s" }, // warm up
        { target: 50, duration: "1m" }, // busy lunchtime
        { target: 0, duration: "15s" }, // cool down
      ],
    },
  },
  thresholds: {
    "http_req_duration{name:create payment}": ["p(95)<500"],
    http_req_failed: ["rate<0.01"],
    double_charges: ["count==0"],
  },
};

// 1. Onboard one merchant per run (setup runs once, before the load)
export function setup() {
  const response = http.post(
    `${BASE_URL}/v1/admin/merchants`,
    JSON.stringify({ name: "Load Test Shop", email: "load@example.com" }),
    { headers: { "Content-Type": "application/json", Authorization: `Bearer ${ADMIN_TOKEN}` } },
  );
  check(response, { "merchant created": (r) => r.status === 201 });
  // Raise the KYC tier, or the basic tier's K50,000 daily limit stops the test early
  const merchant = response.json();
  http.put(
    `${BASE_URL}/v1/admin/merchants/${merchant.id}/kyc-tier`,
    JSON.stringify({ tier: "enhanced" }),
    { headers: { "Content-Type": "application/json", Authorization: `Bearer ${ADMIN_TOKEN}` } },
  );
  return { apiKey: merchant.api_key };
}

// 2. Every iteration: one payment, sometimes retried with the same key
export default function (data) {
  const key = crypto.randomUUID();
  // A different customer each time, so the K20,000 per-customer limit isn't the bottleneck
  const phone = `096${String(Math.floor(Math.random() * 1e7)).padStart(7, "0")}`;
  const body = JSON.stringify({
    amount: 1000 + Math.floor(Math.random() * 50000), // K10 to K510, in ngwee
    phone: phone,
    reference: `LOAD-${key.slice(0, 8)}`,
    description: "Load test",
  });
  const params = {
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${data.apiKey}`,
      "Idempotency-Key": key,
    },
    tags: { name: "create payment" },
  };

  const first = http.post(`${BASE_URL}/v1/payments`, body, params);
  check(first, { "payment created": (r) => r.status === 201 });

  // 3. One in five clients "didn't get the answer" and retries
  if (Math.random() < 0.2) {
    const retry = http.post(`${BASE_URL}/v1/payments`, body, params);
    if (retry.status === 201 && retry.json("id") !== first.json("id")) {
      doubleCharges.add(1); // Must never happen
    }
  }
}
