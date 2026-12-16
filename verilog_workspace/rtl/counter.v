// 4-bit Synchronous Up-Counter with Active-High Reset & Enable
module counter #(
    parameter WIDTH = 4
) (
    input  wire             clk,
    input  wire             rst,
    input  wire             en,
    output reg  [WIDTH-1:0] count,
    output wire             overflow
);
    assign overflow = (count == 4'hF) & en;

    always @(posedge clk) begin
        if (rst) begin
            count <= 4'd0;
        end else if (en) begin
            count <= count + 4'd1;
        end
    end
endmodule
