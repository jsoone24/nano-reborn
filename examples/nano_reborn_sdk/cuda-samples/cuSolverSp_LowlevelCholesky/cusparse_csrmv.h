/* SPDX-License-Identifier: MIT */
/* Copyright (c) 2026 Nano Reborn contributors */
/*
 * cusparseDcsrmv() for the sample cuSolverSp_LowlevelCholesky.
 *
 * CUDA 11 removed this function: y = alpha * A * x + beta * y for a matrix A in CSR form. The CUDA 10.2 release of the
 * sample calls it, so this header offers it on top of cusparseSpMV(), as NVIDIA's cuSPARSE documentation advises.
 */
#ifndef JNR_CUSPARSE_CSRMV_H
#define JNR_CUSPARSE_CSRMV_H

#include <cuda_runtime.h>
#include <cusparse.h>

static inline cusparseStatus_t cusparseDcsrmv(cusparseHandle_t handle, cusparseOperation_t op, int rows, int columns,
                                              int nonzeros, const double *alpha, const cusparseMatDescr_t matrix,
                                              const double *values, const int *row_offsets, const int *column_indices,
                                              const double *x, const double *beta, double *y)
{
    const bool transposed = op != CUSPARSE_OPERATION_NON_TRANSPOSE;
    cusparseSpMatDescr_t a = NULL;
    cusparseDnVecDescr_t in = NULL, out = NULL;
    void *buffer = NULL;
    size_t bytes = 0;
    cusparseStatus_t status =
        cusparseCreateCsr(&a, rows, columns, nonzeros, (void *)row_offsets, (void *)column_indices, (void *)values,
                          CUSPARSE_INDEX_32I, CUSPARSE_INDEX_32I, cusparseGetMatIndexBase(matrix), CUDA_R_64F);

    if (status == CUSPARSE_STATUS_SUCCESS)
        status = cusparseCreateDnVec(&in, transposed ? rows : columns, (void *)x, CUDA_R_64F);
    if (status == CUSPARSE_STATUS_SUCCESS)
        status = cusparseCreateDnVec(&out, transposed ? columns : rows, y, CUDA_R_64F);
    if (status == CUSPARSE_STATUS_SUCCESS)
        status = cusparseSpMV_bufferSize(handle, op, alpha, a, in, beta, out, CUDA_R_64F, CUSPARSE_SPMV_ALG_DEFAULT, &bytes);
    if (status == CUSPARSE_STATUS_SUCCESS && bytes && cudaMalloc(&buffer, bytes) != cudaSuccess)
        status = CUSPARSE_STATUS_ALLOC_FAILED;
    if (status == CUSPARSE_STATUS_SUCCESS)
        status = cusparseSpMV(handle, op, alpha, a, in, beta, out, CUDA_R_64F, CUSPARSE_SPMV_ALG_DEFAULT, buffer);

    /* the kernel may still run; the caller's vectors stay, but the buffer must not go before it ends */
    if (buffer) {
        cudaDeviceSynchronize();
        cudaFree(buffer);
    }
    if (out)
        cusparseDestroyDnVec(out);
    if (in)
        cusparseDestroyDnVec(in);
    if (a)
        cusparseDestroySpMat(a);
    return status;
}

#endif
