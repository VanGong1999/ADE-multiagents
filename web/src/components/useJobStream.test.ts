import {expect,it} from "vitest";
import {ApiError} from "../api/client";
import {MAX_RECONNECTS,reconnectDelay} from "./useJobStream";

it("bounds automatic recovery even if the server repeatedly fails to issue a token",()=>{
  const error=new ApiError(503,"DATABASE_UNAVAILABLE","",false,{retry_after_s:2});
  expect(Array.from({length:MAX_RECONNECTS+1},(_,i)=>reconnectDelay(error,i+1)))
    .toEqual([2000,2000,2000,4000,8000,10000,null]);
});
it.each([400,401,403,404,409,410,422])("does not replay rejected requests: %i",status=>{
  expect(reconnectDelay(new ApiError(status,"REJECTED","",true),1)).toBeNull();
});
it.each([408,429,500,502,503,504])("reconnects after a transient read outage: %i",status=>{
  expect(reconnectDelay(new ApiError(status,"TEMPORARY",""),1)).toBe(500);
});
it("stops if backoff exceeds the automatic retry period",()=>{
  expect(reconnectDelay(new ApiError(429,"RATE_LIMIT","",true,{retry_after_s:90}),1)).toBeNull();
});
it("distinguishes fetch failures from aborted sessions",()=>{
  expect(reconnectDelay(new TypeError("offline"),1)).toBe(500);
  expect(reconnectDelay(new DOMException("session changed","AbortError"),1)).toBeNull();
});
