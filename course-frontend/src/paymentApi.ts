import { z } from 'zod';
import { request } from './api';

const orderSchema=z.object({id:z.string().min(1),environment:z.enum(['SANDBOX','PRODUCTION'])});
export const paymentApi={
  createOrder:(quote_id:string,idempotency_key:string,signal?:AbortSignal)=>request('/api/payments/orders',orderSchema,{
    method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({quote_id,idempotency_key}),
  },signal),
  openOrder:(id:string)=>window.location.assign(`/api/payments/orders/${encodeURIComponent(id)}/page`),
};
