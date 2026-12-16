// Testbench for 4-bit Synchronous Up-Counter
module counter_tb;
    reg        clk;
    reg        rst;
    reg        en;
    wire [3:0] count;
    wire       overflow;

    counter uut (
        .clk(clk),
        .rst(rst),
        .en(en),
        .count(count),
        .overflow(overflow)
    );

    initial clk = 0;
    always #5 clk = ~clk;

    initial begin
        $dumpfile("counter.vcd");
        $dumpvars(0, counter_tb);

        rst = 1; en = 0;
        #12;
        rst = 0; en = 1;
        #170;
        en = 0;
        #20;
        $display("Final count = %d, overflow = %b", count, overflow);
        $finish;
    end

    always @(posedge clk) begin
        $display("t=%0t | rst=%b en=%b | count=%d (0x%h) | ovf=%b", $time, rst, en, count, count, overflow);
    end
endmodule
